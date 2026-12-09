# Contributing

- Keep the runtime free of third-party dependencies (standard library only, Python 3.11+).
- Every change comes with tests; coverage must stay at 100% of lines and branches.
- Tests must never start a real `claude` process: use the fake executable from `tests/conftest.py`.
- `install.sh` is POSIX sh (it must run under dash) and must pass `shellcheck --shell=sh`.
- Run before opening a pull request:

  ```bash
  .venv/bin/ruff check src tests scripts
  PYTHONSAFEPATH=1 .venv/bin/coverage run -m pytest && .venv/bin/coverage report
  RC_SHEPHERD_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py
  # install.sh line coverage (must stay at 100%, checked in CI):
  mkdir -p coverage && INSTALL_SH_RUNNER="kcov --include-path=$PWD/install.sh $PWD/coverage/install-sh" \
    RC_SHEPHERD_INTEGRATION=1 .venv/bin/pytest tests/test_install_script.py
  ```

- Do not commit secrets, personal paths or logs containing session URLs.

## Python packages

Every Python package used to build, develop or test comes from `requirements/*.txt`: exact versions with their hashes, installed with `--require-hashes --only-binary :all:` (wheels only, so no setup code runs at install time). The runtime itself has no dependencies.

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

## Standalone executable

```bash
python3.14 -m venv /tmp/build-venv
/tmp/build-venv/bin/pip install --require-hashes --only-binary :all: -r requirements/standalone.txt
/tmp/build-venv/bin/python -I scripts/build_standalone.py        # dist/rc-shepherd-linux-<arch>
python3 -I scripts/smoke_standalone.py dist/rc-shepherd-linux-amd64 --version "$(cat .version)" --systemd
```

The smoke test runs the executable with a fake `claude`, in the foreground and (`--systemd`) as a transient systemd user unit, in a temporary home folder. Its `--service` mode installs the real `rc-shepherd.service` and is meant for CI machines only.

## Releases

The version lives in `.version`; `CHANGELOG.md` needs a `## X.Y.Z` section for it.

1. In the pull request, raise `.version` and add its changelog section. CI then builds the executables for both architectures and publishes them as the prerelease `vX.Y.Z-prN.gSHA7`, replaced by every push.
2. Merge. The release workflow runs the whole CI again on `main`, then publishes the release `vX.Y.Z` (tag, changelog section, executables, `SHA256SUMS.txt`) and removes the candidates.

A pull request that leaves `.version` alone passes once that version is released.

## CI

Branch protection needs one required check: `CI result`. It fails unless every CI job succeeded, so renamed or added jobs need no settings change. Actions are pinned to commit SHAs, downloaded tools (gitleaks, actionlint) to a SHA-256 in the workflow, Python packages to hashes; checkouts keep no credentials, and only the jobs that publish releases get a write token.
