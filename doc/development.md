# Development

## Rules

- The runtime uses the Python standard library only (Python 3.11+).
- Every change comes with tests; coverage stays at 100% of lines and branches.
- Tests never start a real `claude`: use the fake executable from `tests/conftest.py`.
- `install.sh` is POSIX sh (it must run under dash), passes `shellcheck --shell=sh`, and stays at 100% line coverage (kcov, in CI).
- Repository content is in English. Every file that can hold a comment starts with the license header:

  ```
  # Copyright (c) 2026 kogeler
  # SPDX-License-Identifier: MIT
  ```

- Do not commit secrets, personal paths or logs containing Remote Control links.

## Set up and check

```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r requirements/dev.txt   # exact versions, by hash
.venv/bin/pip install --no-build-isolation --no-deps -e .

.venv/bin/ruff check src tests scripts
PYTHONSAFEPATH=1 .venv/bin/coverage run -m pytest && .venv/bin/coverage report     # 100% lines and branches
ROUSEABOUT_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py             # a full install.sh run
shellcheck --shell=sh install.sh
# install.sh line coverage (checked in CI):
mkdir -p coverage && INSTALL_SH_RUNNER="kcov --include-path=$PWD/install.sh $PWD/coverage/install-sh" \
  ROUSEABOUT_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py
```

`tests/test_tracking.py` runs real processes (never a real `claude`) to check that nothing a server starts escapes the supervisor: the fake `claude` (`FAKE_SESSION=command`) starts a session that runs a command in a process session of its own, leaves a process in the background and keeps a helper, as Claude Code does. Made-up `/proc` entries that carry rouseabout's marks use pids above any real one (`conftest.FAKE_PID`), so that code stopping marked processes can never hit a real process.

## Python packages

Every Python package used to build, develop or test comes from `requirements/*.txt`: exact versions with their hashes, installed with `--require-hashes --only-binary :all:` (wheels only, so no setup code runs at install time).

- `build.txt`: the build backend, used by `install.sh`. Keep `[build-system] requires` in `pyproject.toml` on the same hatchling version.
- `dev.txt`: `build.txt` plus the test and lint tools. `ci.txt`: `dev.txt` plus uv and pip-audit.
- `standalone.txt`: PyInstaller, which builds the standalone executables (Python 3.14 only).

To change a package, edit the `.in` file, then regenerate the files together. Pick a cutoff date at least a week in the past: compromised releases are usually found and removed within days. Dependabot proposes updates weekly, with the same seven-day delay.

```bash
for name in build dev ci; do
  uv pip compile --universal --python-version 3.11 --generate-hashes --exclude-newer YYYY-MM-DD \
    requirements/$name.in -o requirements/$name.txt
done
uv pip compile --universal --python-version 3.14 --generate-hashes --exclude-newer YYYY-MM-DD \
  requirements/standalone.in -o requirements/standalone.txt
git diff requirements/   # review every new package and version before committing
```

## The standalone executable

```bash
python3.14 -m venv /tmp/build-venv
/tmp/build-venv/bin/pip install --require-hashes --only-binary :all: -r requirements/standalone.txt
/tmp/build-venv/bin/python -I scripts/build_standalone.py        # dist/rouseabout-linux-<arch>
python3 -I scripts/smoke_standalone.py dist/rouseabout-linux-amd64 --version "$(cat .version)" --systemd
```

The smoke test runs the executable with a fake `claude`, in a temporary home folder: in the foreground (the hub, `open`, `close` refused while a session runs a command and forced, a server killed alone with its session and that session's command, the supervisor killed outright, a second supervisor), through the hub's MCP tools, and (`--systemd`) as a transient notify unit with a watchdog, including its main process killed. Its `--service` mode installs the real `rouseabout.service` and is meant for CI machines only.

## Releases

The version lives in `.version`; `CHANGELOG.md` needs a `## X.Y.Z` section for it.

1. In the pull request, raise `.version` and add its changelog section. CI then builds the executables for both architectures and publishes them as the prerelease `vX.Y.Z-prN.gSHA7`, replaced by every push.
2. Merge. The release workflow runs the whole CI again on `main`, then publishes the release `vX.Y.Z` (tag, changelog section, executables, `SHA256SUMS.txt`) and removes the candidates.

A pull request that leaves `.version` alone passes once that version is released.

## CI

Branch protection needs one required check: `CI result`. It fails unless every CI job succeeded, so renamed or added jobs need no settings change. Actions are pinned to commit SHAs, downloaded tools (gitleaks, actionlint) to a SHA-256 in the workflow, Python packages to hashes; checkouts keep no credentials, and only the jobs that publish releases get a write token.

## Visual assets

`doc/assets/demo.svg` (the animated terminal at the top of the README, CSS only, still for reduced motion) and `doc/assets/social-preview.png` (the repository link preview, 1280×640, set in GitHub → Settings → General → Social preview) are generated:

```bash
python3 doc/assets/src/make_demo.py doc/assets/demo.svg
# social-preview.png: render doc/assets/src/social-preview.html at 1280×640 in a headless browser, e.g.
chromium --headless --hide-scrollbars --window-size=1280,640 \
  --screenshot=doc/assets/social-preview.png doc/assets/src/social-preview.html
```

Neither uses Anthropic's colors or logo, and both say "unofficial" or show only rouseabout's own output.
