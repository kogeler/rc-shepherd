# TODO: follow-up from the security audit

A backdoor and supply-chain audit was run on 2026-12-03 at commit `97a5259`
(v0.6.1 + documentation). No malicious code was found. The items below are
weaknesses found by it; version 0.7.0 closes the code changes.

Sections 1-3 are the fixes to make before trying the tool in real use. None of them
changes the architecture. The code changes are done (2026-12-08); the open items are
deployment steps and habits. Section 4 lists optional architectural changes that need a
large rewrite: revisit them only if the tool proves useful.

## What was checked

- All 43 files were read in full: `src/`, `install.sh`, workflows, all tests, documentation.
- At runtime only the standard library is used. There are no network calls (`socket` is
  used only for `gethostname()`), and no `eval`/`exec`, base64, pickle or `shell=True`.
- The only processes started are `claude`, the `on_failure` command, `systemctl`,
  `loginctl` and `journalctl`.
- Disk writes go only to the config file, the unit file and the private state folder.
- `~/.claude.json` is read only for its `projects` key. `~/.claude/.credentials.json` is
  never opened. For transcripts, only modification times are read.
- Text files contain no bidi characters, zero-width characters or control characters.
- Git history: 13 commits, no deleted files, no dangling objects, no hooks or submodules.
  All 110 blobs in the history were scanned for suspicious patterns.
- The PNG has no data after `IEND`. The SVG and HTML have no scripts and no external references.
- The 0.6.1 wheel and sdist on PyPI are byte-identical to the GitHub release artifacts.
  The file hashes in the wheel's `RECORD` match `src/` at `HEAD`.
- All 6 pinned GitHub Actions SHAs match the official tags.

## 1. Supply chain (most important)

### 1.1. `install.sh` and links pointed to another repository

- [x] Drop installing from git: `install.sh` now runs from a checkout only (`REPO_URL`,
  `--ref` and `RC_SHEPHERD_REF` are gone; `--source` still takes any pip requirement, and
  the build requirements come from the checkout the script belongs to).
- [x] Fix the URLs in the comment and the help text of `install.sh`.
- [x] Fix `[project.urls]` in `pyproject.toml` (the Issues link is gone: issues are
  disabled on the repository).
- [x] Fix the links in `README.md` (relative links to files in the repository) and in
  `.github/ISSUE_TEMPLATE/config.yml`.
- [x] Remove the `curl | sh` and `pipx install rc-shepherd` install instructions from the
  README; the demo (`docs/assets/demo.svg`) shows an install from a clone.

Why: when `install.sh` was not run from a clone (`curl | sh` or a copied script), it
installed the unpinned `main` branch of another GitHub repository. The `rc-shepherd`
package on PyPI is not built from this repository: do not install from there (the README
says so).

### 1.2. The build dependency is not pinned

- [x] Install without running unpinned code from PyPI: `requirements/build.txt` pins
  hatchling and its dependencies with hashes; `install.sh` installs it with
  `--require-hashes --only-binary :all:`, then builds with `--no-build-isolation --no-deps`.
  `pyproject.toml` requires the same `hatchling==1.33.0`.

Why: `pyproject.toml` required `hatchling>=1.25`, so pip or uv downloaded the latest
hatchling and its dependencies at every install and ran them. Tested: the install works
with pip and with uv, and fails when a hash in `requirements/build.txt` does not match.
The lock files were generated with releases older than 2026-11-24, and every hash was
compared with the digests published on PyPI. How to update them: `CONTRIBUTING.md`.

## 2. Hardening

Items 2.1 and 2.2 share one precondition: something can already write files as the same
user (for example, a session after a prompt injection). Such a process can also persist
through `~/.bashrc`, `~/.claude/settings.json` or rc-shepherd's own venv. So these are
not privilege escalations, but extra levers worth removing. The real isolation boundary
here is the LXD container and which credentials and MCP servers are reachable from it.

### 2.1. The unit imports modules from the home folder

- [x] Add `-P` to `ExecStart` (`src/rc_shepherd/service.py`) and update the test.
- [x] `doctor` warns about a unit written without `-P`: upgrading with `install.sh` keeps
  the existing unit.
- [ ] At deployment: write the unit with `rc-shepherd service install` (the installer
  offers it on a first install).

Why: the unit runs `python -m rc_shepherd` with `WorkingDirectory=%h`. With `-m`, Python
puts the working folder first in `sys.path`, so `~/json.py` or `~/rc_shepherd/` would
run inside the supervisor. Checked with the installed package: a planted
`rc_shepherd/__main__.py` in the working folder runs without `-P` and is ignored with it.
`-I` is not suitable: it ignores `PYTHONUNBUFFERED=1` from the unit.

### 2.2. `allow_bypass` can be bypassed: the config is code

- [x] Extend `_check_bypass` (`src/rc_shepherd/config.py`): without `allow_bypass = true`,
  `extra_args` may only hold an allow-list of flags (`SAFE_EXTRA_FLAGS`, taken from
  `claude remote-control --help` of Claude Code 2.1.332) that cannot change permissions or
  what sessions load. A deny-list missed `--settings`, whose file can set
  `bypassPermissions` too, and would miss flags added to Claude Code later.
- [x] Add `doctor` warnings for non-empty `extra_args`, `env` (variable names only, not
  the values), `settings`, `on_failure` and a non-default `claude_bin`.

Why: the check only looked at the `permission_mode` field. The same or a stronger effect
came from:

- `extra_args = ["--permission-mode", "bypassPermissions"]`: the arguments were not
  checked and are appended to the command as is (`supervisor.py`, `build_command`);
- `env`: any variable name is accepted, including `PATH` and `LD_PRELOAD`.
  Verified: `Popen` looks up `claude` through the `PATH` of the environment it is given;
- `settings`: a Claude Code settings file with hooks;
- `claude_bin`: any executable;
- `on_failure`: any command, outside Claude's permission system.

These checks only narrow the problem: whoever can write the config can still run code
through `on_failure`, `claude_bin` or `settings`; `doctor` now makes that visible.
Protecting the config itself from writes is an architectural change: see 4.1.

### 2.3. Deployment settings

- [ ] Use `mode = "list"` with explicit `[[project]]` entries instead of `auto`.
- [ ] Leave `permission_mode` empty or `default`; do not enable `bypassPermissions`.
- [ ] Do not use `extra_args`, `env`, `settings` or `on_failure` unless needed.
- [ ] Run `rc-shepherd doctor` after every config change: it lists those options.

Why: by default (`mode = "auto"`, `roots = ["~"]`), every trusted project in the home
folder that already has sessions is reachable through Remote Control. Anyone signed in to
the Claude account can open a session in any of them.

## 3. Low priority

- [x] Delete `release.yml` (publishing to PyPI is not needed). `CONTRIBUTING.md`
  describes releases as tags only.
- [x] Pin the Python packages in CI: every job installs `requirements/dev.txt` or
  `requirements/ci.txt` by hash. Actions are not enabled on GitHub yet. The CI steps
  were run in a throwaway Debian trixie container (Python 3.13, kcov 43): tests, 100%
  coverage, `install.sh` at 100% of lines under kcov, the dash pass, pip-audit, gitleaks.
  A real install was also run in a container booted with systemd: user service with `-P`,
  a planted module ignored, the `extra_args` allow-list, upgrade and uninstall. The unit
  tests and 100% coverage also pass on Python 3.11, 3.12 and 3.13 (the CI matrix) in
  throwaway containers.
- [x] Hide `env` values: `config show`, `list --json`, `status --json` and `state.json`
  show `<hidden>` instead (`ServerOptions.as_dict`); `doctor` shows only the names.
- [ ] Still, do not keep secrets in the config's `env`: the config file holds them in
  clear text, and every session can read its own environment (so can a prompt injection).
- [ ] Keep in mind that Remote Control session links end up in the service journal
  (documented in `SECURITY.md`); do not publish the logs. They come from Claude Code's own
  output, so hiding them would mean filtering it: not worth it.
- [x] `service install` and `doctor` check the `PATH` written into the unit, and `doctor`
  also a `PATH` set in `env` (`service.path_problems`): empty or relative entries, and
  folders (or their parents, or symbolic link targets) that another user owns or can write
  to. A folder writable by the user's own private group is accepted.
- [ ] At deployment, read those warnings (`install.sh` runs `doctor` at the end) and set
  `--path` if needed.
- [ ] Enable private vulnerability reporting on the repository (GitHub: Settings, Code
  security): it is off, so the link in `SECURITY.md` and
  `.github/ISSUE_TEMPLATE/config.yml` leads nowhere. Issues are disabled too.
- [x] Version 0.7.0 (`src/rc_shepherd/__init__.py`, `CHANGELOG.md`). Tag `v0.7.0` once
  the changes are committed (`CONTRIBUTING.md`, Releases).

## 4. Optional: architectural changes (later, only if the tool proves useful)

Not needed for the first deployment. Each item here means a large rewrite.

### 4.1. Move the config and the install out of the user's reach

- [ ] Design a root-owned layout: the config in `/etc/rc-shepherd/`, a system unit with
  `User=`, and the venv outside the home folder (e.g. `/opt/rc-shepherd`).

Why: everything rc-shepherd trusts (config, user unit, venv) lives in the home folder,
so anything running as the user can change it (see 2.2). Making the files owned by root
is not enough while they stay in the home folder: the user can rename the parent folder
and create a new one.

What has to change:

- `service.py` writes a user unit and calls `systemctl --user`, and `inside_unit`
  detects a user-unit cgroup;
- `install.sh` installs into `~/.local` and never uses `sudo`;
- a system unit has no `XDG_RUNTIME_DIR`, so the CLI and the supervisor would disagree
  on the state path (`config.py:145`);
- `enable` and `disable` write the config, so they would need root.
