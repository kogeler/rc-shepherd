# rouseabout documentation

rouseabout keeps one Claude Code Remote Control environment, the hub, always available in the Claude app, and starts your projects' servers when you ask it to. See the [README](../README.md) for the short version.

## Use it

1. [Installation](installation.md): the one-command installer, PyPI, the standalone executable, the service, uninstalling, where files go.
2. [Getting started](getting-started.md): logging in, choosing project roots, trusting projects, the first session from the phone.
3. [The hub](hub.md): its tools, how it is locked down, its lifecycle, started projects.
4. [Configuration](configuration.md): every key of `config.toml`.
5. [Commands](commands.md): the command line and its exit codes.
6. [Troubleshooting](troubleshooting.md): `doctor`, common problems and their fixes, limitations.

## Understand it

- [How it works](how-it-works.md): the supervisor, discovery, a server's life, idle detection, Claude Code updates, process tracking, the service, state files.
- [Security](security.md): what can be reached, how the hub is restricted, what the configuration can do. Reporting a vulnerability: [SECURITY.md](../SECURITY.md).
- [Usage and terms](usage-and-terms.md): Anthropic's terms, and when you do not need rouseabout.

## Work on it

- [Development](development.md): rules, checks, Python packages, the standalone build, releases, CI, visual assets.
- [AGENTS.md](../AGENTS.md): the entry point for AI agents.
- [CHANGELOG.md](../CHANGELOG.md) and [TODO.md](../TODO.md).
