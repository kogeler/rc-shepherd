# Contributing

- Keep the runtime free of third-party dependencies (standard library only, Python 3.11+).
- Every change comes with tests; coverage must stay at 100% of lines and branches.
- Tests must never start a real `claude` process: use the fake executable from `tests/conftest.py`.
- `install.sh` is POSIX sh (it must run under dash) and must pass `shellcheck --shell=sh`.
- Run before opening a pull request:

  ```bash
  .venv/bin/ruff check src tests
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

To change a package, edit the `.in` file, then regenerate the three files together. Pick a cutoff date at least a week in the past: compromised releases are usually found and removed within days.

```bash
for name in build dev ci; do
  uv pip compile --universal --python-version 3.11 --generate-hashes --exclude-newer YYYY-MM-DD \
    requirements/$name.in -o requirements/$name.txt
done
git diff requirements/   # review every new package and version before committing
```

## Releases

rc-shepherd is not published to PyPI and has no release workflow. To mark a version:

1. Set `__version__` in `src/rc_shepherd/__init__.py` and add its `## X.Y.Z` section to `CHANGELOG.md`.
2. Tag and push: `git tag -a vX.Y.Z -m "rc-shepherd X.Y.Z" && git push origin vX.Y.Z`.
3. Install it with `git checkout vX.Y.Z && sh install.sh`.
