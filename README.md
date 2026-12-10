# rouseabout

**Start any of your Claude Code projects from your phone.**

One always-on Remote Control environment, the **hub**, in the Claude app. Ask it to start a project, pick the new environment a few seconds later, and work. Idle projects close by themselves.

[![CI](https://github.com/kogeler/rouseabout/actions/workflows/ci.yml/badge.svg)](https://github.com/kogeler/rouseabout/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Coverage 100%](https://img.shields.io/badge/coverage-100%25-brightgreen)
![Dependencies: Python standard library only](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

![rouseabout demo: install, login, service install, list, open, status](doc/assets/demo.svg)

## Why

[Claude Code Remote Control](https://code.claude.com/docs/en/remote-control) serves one folder per process, and the Claude app can only pick among the ones already running. Keeping a server alive for every project costs memory; starting one means SSH and tmux. rouseabout keeps just the hub running and starts the rest when you ask.

- 📱 **Any project, from the app.** Every trusted folder under your project roots, by name: `api`, or `work/api`.
- 🔒 **A hub that can do nothing else.** No shell, no files, no web: four tools to list, start, track and stop projects.
- 🪶 **Cheap when idle.** Started projects close after 4 idle hours; nothing to declare per project.
- 🛡️ **Nothing escapes it.** Crashes restart with backoff, a watchdog restarts a hung supervisor, every process a server starts is tracked.
- 🔄 **Update-aware.** Servers move to a new Claude Code once their sessions are idle.
- 📦 **One small service.** A systemd user unit, the Python standard library only, or a single standalone executable.

## Quick start

Needs Linux with systemd and [Claude Code](https://code.claude.com/docs/en/setup) on a plan with Remote Control; Python 3.11+, or the [standalone executable](doc/installation.md#the-standalone-executable).

```bash
git clone https://github.com/kogeler/rouseabout && sh rouseabout/install.sh
rouseabout login                 # once: the hub's own Claude login
rouseabout trust ~/projects/api  # once per project: accept Claude Code's trust prompt
rouseabout service install       # start it, now and at every boot
```

Then open the Claude app, pick **hub**, and say "start api".

## Documentation

| | |
| --- | --- |
| [Installation](doc/installation.md) | `install.sh`, the standalone executable, the service, uninstalling |
| [Getting started](doc/getting-started.md) | Logging in, trusting projects, choosing roots, the first session from the phone |
| [The hub](doc/hub.md) | What the hub can do and how it is locked down |
| [Configuration](doc/configuration.md) | Every key of `config.toml` |
| [Commands](doc/commands.md) | The command line |
| [How it works](doc/how-it-works.md) | Supervisor, discovery, idle detection, updates, process tracking |
| [Security](doc/security.md) | The security design |
| [Troubleshooting](doc/troubleshooting.md) | `doctor`, common problems, limitations |
| [Usage and terms](doc/usage-and-terms.md) | Anthropic's terms, and when you do not need rouseabout |
| [Development](doc/development.md) | Tests, builds, releases, CI |

Working on the code with an AI agent? Start at [AGENTS.md](AGENTS.md).

> **Unofficial.** rouseabout is an independent community project, not affiliated with, endorsed by or supported by Anthropic. It runs the official, unmodified Claude Code CLI with your own account. "Claude" and "Claude Code" are trademarks of Anthropic.

## License

[MIT](LICENSE)
