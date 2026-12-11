# Contributing

Thank you for helping. Before opening a pull request:

- read [doc/development.md](doc/development.md): the rules, how to set up and run the checks, and how releases work;
- keep the runtime on the Python standard library and coverage at 100% of lines and branches;
- never start a real `claude` in tests: use the fake one from `tests/conftest.py`;
- update the matching page in [doc/](doc/README.md) when behaviour changes, and `CHANGELOG.md` for user-visible changes;
- do not commit secrets, personal paths or logs containing Remote Control links.

Working with an AI agent? Point it at [AGENTS.md](AGENTS.md).
