# Changelog

## 0.8.0

- Standalone executables for Linux (`rc-shepherd-linux-amd64`, `rc-shepherd-linux-arm64`): one file with Python 3.14 inside, nothing else to install. Each GitHub release carries them with `SHA256SUMS.txt`. They need glibc 2.39 or newer (Ubuntu 24.04, Debian 13 or later). `install.sh` still installs from a clone, as before.
- `service install` run from the standalone executable writes a unit that starts the executable itself, and `doctor` no longer asks such a unit for Python's `-P`. `status`, `reload` and `restart` recognize a supervisor started from it.
- The version lives in the `.version` file at the repository root.
- Releases: merging a raised `.version` into `main` publishes the GitHub release `vX.Y.Z` with the executables, after the full CI passes. A pull request that raises `.version` publishes its executables as a prerelease `vX.Y.Z-prN.gSHA`, replaced on every push and removed when the release is published.
- CI: one required check, `CI result`, covers every job; jobs run on Ubuntu 26.04 (the executables are built on 24.04). New jobs check the version, lint the workflows (actionlint), review dependency changes, and build and smoke-test the executables on both architectures, also as a systemd user service. CodeQL moved into the CI workflow. Every job checks out without keeping credentials and has a time limit; Dependabot also updates the Python requirements, with a seven-day cooldown.

## 0.7.0

Hardening after a security audit of 0.6.1 (pull request #1).

- The service runs Python with `-P`: a module in the home folder (the unit's working folder) can no longer replace one that rc-shepherd imports. `doctor` reports a unit written without it: run `rc-shepherd service install` again to update it.
- `extra_args` accept only flags that cannot change permissions or what sessions load (`--verbose`, `--debug`, `--debug-file`, `--remote-control-session-name-prefix`, `--[no-]create-session-in-dir`); any other flag, such as `--permission-mode` or `--settings`, needs `allow_bypass = true`.
- `doctor` warns about `extra_args`, `env` (variable names only), `settings`, `on_failure` and a custom `claude_bin`.
- `env` values are no longer shown: `config show`, `list --json`, `status --json` and the state file give `<hidden>` instead.
- `service install` and `doctor` warn when the service's `PATH` (or one set in `env`) has an empty or relative entry, or a folder that another user owns or can write to.
- `install.sh` runs from a checkout only: installing from GitHub without one (`curl | sh`) and `--ref` are gone. It installs the build backend from `requirements/build.txt` (exact versions, checked by hash, wheels only) and builds without fetching anything else. Development and CI use `requirements/dev.txt` and `requirements/ci.txt` the same way.
- No longer published on PyPI: install from a clone. The release workflow is gone, and the links point to this repository.
- README: animated terminal demo; repository link preview image (`docs/assets/`).

## 0.6.1

- Published on PyPI: `pipx install rc-shepherd` or `uv tool install rc-shepherd`.
- README: clearer introduction, badges, and absolute links so that it renders on PyPI; PyPI metadata (project links, classifiers); issue and pull request templates.

## 0.6.0

- Claude Code updates: a server restarts on the new version once its sessions are idle (no running command, no transcript change for `idle_after`, default 30 minutes). Before, it waited for a server without sessions, which never happens: every server keeps a session open in its folder.
- `service logs` shows only rc-shepherd's own lines; `--all` adds what the sessions' programs log (`sudo`, `docker`…). New units log as `rc-shepherd`.

## 0.5.3

- A root folder (such as `~/projects`) is served like any project when Claude Code trusts it and it has sessions; the option that controlled it in 0.5.0 to 0.5.2 is gone.

## 0.5.2

- The home folder is never served, and `list` says why: Claude Code never saves the trust of the home folder, so `claude remote-control` refuses to run there. 0.5.1 wrongly documented that it would be served. For sessions not tied to one project, use a trusted folder such as `~/hub`.

## 0.5.1

- Tried to serve the home folder by default (see 0.5.2).

## 0.5.0

- Discovery follows Claude Code by default: every trusted project with sessions anywhere in the home folder is served (`roots = ["~"]`, `depth = 0` for any depth). `roots` and `depth` are now optional filters; folders inside hidden ones (such as `.claude/worktrees`) are never served. **Behaviour change**: with the default settings, projects outside `~/projects` or deeper than one level are now served too; set `roots = ["~/projects"]` and `depth = 1` to keep the previous behaviour.
- With the default `depth = 0`, roots are no longer walked every minute: only Claude's own project list is read.

## 0.4.1

- `install.sh` always reinstalls: running it again, or with `--ref`, now installs that commit even when the version number did not change (pip kept the installed copy).

## 0.4.0

- `install.sh`: one-line install (`curl ... | sh`) into a dedicated virtual environment, with upgrade, `--uninstall` and `--purge`; installs bash completion and offers to install or restart the service.
- Missing or expired Claude login: detected from the server output, reported in `status` and `doctor`, retried at the longest delay, and `on_failure` runs at once (`{reason}` is `login`).
- Claude Code updates: servers still on the previous version are flagged in `status` and `doctor`; with `restart_on_update = "idle"` (default) each one restarts on the new version once it has no session.
- `service uninstall --purge [--yes]` also removes the configuration and the runtime state.
- `completion bash|zsh` prints a shell completion script (project names for `restart`).
- Tagged releases on GitHub (wheel, sdist, `SHA256SUMS`, `install.sh`), ready for PyPI trusted publishing.
- Security: the state folder must be a private folder owned by you (without `XDG_RUNTIME_DIR` it is now `/tmp/rc-shepherd-<uid>`, one level only), the CLI only signals a live rc-shepherd pid, `%` and `$` are escaped in the systemd unit, bash completion never expands project names, and `install.sh` does nothing if its download is cut short. CodeQL and `SECURITY.md` added.

## 0.3.0

- Project named rc-shepherd (command, package, service, config and state paths); not affiliated with Anthropic.

## 0.2.0

- Package with an `rc-shepherd` entry point (no runtime dependencies).
- Configuration: discovery modes (`auto` / `list`), several roots and depth, allow/deny globs, recent activity filter, `max_servers`, per-project options (`permission_mode`, `spawn`, `capacity`, `settings`, `chrome`, `name_template`, `extra_args`, `env`), memory guard, `on_failure` hook, JSON logs.
- `bypassPermissions` requires `allow_bypass = true`.
- Hot reload with `reload`; option changes apply on the next restart, or immediately with `reload --apply`.
- New commands: `enable`, `disable`, `config show|check|init`, `doctor`, `service install|uninstall|status|logs`, `restart --all`, `run --dry-run`, `--json` output.
- An invalid configuration exits with code 78 so systemd does not restart in a loop.

## 0.1.0

- First supervisor: one `claude remote-control` per project with Claude sessions, restart with backoff, manual servers left alone.
