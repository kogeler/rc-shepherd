# Installation

## Requirements

- Linux with systemd (user services) and `/proc`.
- [Claude Code](https://code.claude.com/docs/en/setup), signed in with a Claude account whose plan includes Remote Control.
- Python 3.11 or newer for the package from PyPI and for `install.sh`; nothing for the standalone executable (glibc 2.39 or newer: Ubuntu 24.04, Debian 13 or later).

## From PyPI

rouseabout has no dependencies: the package holds rouseabout alone. Install it as a tool, in a virtual environment of its own that stays:

```bash
uv tool install rouseabout      # or: pipx install rouseabout
rouseabout service install      # from that installation
```

Not with `uvx rouseabout` or `pipx run rouseabout`: they run it from a cache that is cleaned from time to time, and `service install` refuses to write a unit that runs it from there. `uvx rouseabout mcp` is fine for an MCP client: it only talks to the service.

Bash completion:

```bash
mkdir -p ~/.local/share/bash-completion/completions
rouseabout completion bash > ~/.local/share/bash-completion/completions/rouseabout
```

To upgrade, `uv tool upgrade rouseabout` (or `pipx upgrade rouseabout`), then `rouseabout service install` again: it restarts the service on the new version. To uninstall, `rouseabout service uninstall` (`--purge` also removes the configuration, the state and the hub's folder and login), then `uv tool uninstall rouseabout` (or `pipx uninstall rouseabout`).

Each [release](https://github.com/kogeler/rouseabout/releases) also carries the same wheel and sdist, in `SHA256SUMS.txt`; PyPI holds their provenance attestations.

## With install.sh

```bash
git clone https://github.com/kogeler/rouseabout
sh rouseabout/install.sh
```

The installer works from the checkout it belongs to:

- installs it into its own virtual environment, `~/.local/share/rouseabout/venv`, and links `rouseabout` into `~/.local/bin`;
- downloads only the build backend, at the versions and hashes pinned in `requirements/build.txt`;
- installs bash completion;
- offers to install (or restart) the systemd user service.

Options:

| Option | Effect |
| --- | --- |
| `--yes` | Answer yes to every question |
| `--no-service` | Do not install or restart the service |
| `--source SPEC` | Install another checkout, a wheel or `git+file:///path/to/repo@TAG` instead |
| `--uninstall [--purge]` | Remove the service, the command and its virtual environment; `--purge` also removes the configuration, the state and the hub's folder and login |

To upgrade, pull the checkout and run `install.sh` again.

## The standalone executable

Every [release](https://github.com/kogeler/rouseabout/releases) carries `rouseabout-linux-amd64` and `rouseabout-linux-arm64`: one file each, with Python 3.14 inside. Check it, then put it where only you (or root) can write:

```bash
sha256sum -c --ignore-missing SHA256SUMS.txt
install -m 0755 rouseabout-linux-amd64 ~/.local/bin/rouseabout
```

## The service

```bash
rouseabout service install
```

writes `~/.config/systemd/user/rouseabout.service`, enables and starts it. The unit runs `rouseabout run` with the `PATH` of the shell you ran this from (`--path` to set another): the servers, their sessions and the lookup of `claude` use it. Run it again from a shell where `claude` works if you install Claude Code somewhere else later.

So that the service keeps running when you log out, enable lingering once:

```bash
sudo loginctl enable-linger "$USER"
```

`rouseabout service status` and `rouseabout service logs [-f]` wrap `systemctl` and `journalctl`.

## Uninstalling

```bash
rouseabout service uninstall            # stop and remove the service
rouseabout service uninstall --purge    # also the configuration, the state and the hub's folder and login
sh rouseabout/install.sh --uninstall    # also the command and its virtual environment
uv tool uninstall rouseabout            # or pipx uninstall rouseabout: the command, when installed from PyPI
```

`--purge` removes nothing while a supervisor still runs (the service, or a `rouseabout run` of yours), and is refused from a session the service runs: run it in a terminal. `install.sh --uninstall` leaves a unit that runs another installation alone, with the configuration and the hub's login it shares, and removes only its own virtual environment from `~/.local/share/rouseabout`.

## Files

| Path | What |
| --- | --- |
| `~/.config/rouseabout/config.toml` | Configuration ([reference](configuration.md)) |
| `~/.local/state/rouseabout/` | The hub's folder, its own Claude configuration and login, the setup folder |
| `$XDG_RUNTIME_DIR/rouseabout/` | Runtime state: `state.json`, the started projects (`open.json`), the hub's settings, the lock; gone at reboot |
| `~/.local/share/rouseabout/venv` | The virtual environment of `install.sh` (`uv tool` and `pipx` keep theirs in their own folders) |

Next: [Getting started](getting-started.md).
