#!/bin/sh
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
# rouseabout installer for Linux (systemd user service).
#
#   git clone https://github.com/kogeler/rouseabout && sh rouseabout/install.sh
#   sh install.sh [--yes] [--no-service] [--source SPEC]
#   sh install.sh --uninstall [--purge] [--yes]
#
# Run it from a checkout. It installs that checkout (or --source) into its own
# virtual environment, links the command into ~/.local/bin, installs bash
# completion, then offers to install (or restart) the user service. The build
# backend comes from PyPI pinned by hash (requirements/build.txt): nothing
# unpinned is downloaded.
set -eu

DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_DIR/rouseabout"
VENV="$APP_DIR/venv"
BIN_DIR="${ROUSEABOUT_BIN_DIR:-$HOME/.local/bin}"
COMPLETION_FILE="$DATA_DIR/bash-completion/completions/rouseabout"
UNIT_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/rouseabout.service"
UNIT_NAME="rouseabout.service"
# Test hooks: where answers are read and how "am I inside the service" is detected.
TTY="${ROUSEABOUT_TTY:-/dev/tty}"
CGROUP_FILE="${ROUSEABOUT_CGROUP:-/proc/self/cgroup}"

ASSUME_YES=0
SERVICE=1
UNINSTALL=0
PURGE=0
SOURCE="${ROUSEABOUT_SOURCE:-}"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
Usage: install.sh [options]

  --yes             answer yes to every question (install or restart the service)
  --no-service      do not install or restart the systemd user service
  --source SPEC     pip requirement to install instead of this checkout, e.g.
                    another checkout, a wheel or git+file:///path/to/repo@TAG
  --uninstall       remove the service, the command and its virtual environment
  --purge           with --uninstall: also remove the configuration, the state
                    and the hub's folder and login
  -h, --help        show this help

Environment: ROUSEABOUT_SOURCE, ROUSEABOUT_PYTHON, ROUSEABOUT_BIN_DIR,
XDG_DATA_HOME, XDG_CONFIG_HOME, XDG_STATE_HOME.
EOF
}

# Everything runs from main, called on the last line: a truncated copy of this file
# never reaches the call, so nothing is executed.
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --yes|-y) ASSUME_YES=1 ;;
            --no-service) SERVICE=0 ;;
            --source) [ $# -ge 2 ] || die "--source needs a value"; SOURCE="$2"; shift ;;
            --uninstall) UNINSTALL=1 ;;
            --purge) PURGE=1 ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
        shift
    done

    # ask QUESTION DEFAULT(y|n): reads the answer from the terminal, even when stdin is not one.
    ask() {
        if [ "$ASSUME_YES" = 1 ]; then
            return 0
        fi
        if ! (: <"$TTY") 2>/dev/null; then
            return 1
        fi
        if [ "$2" = y ]; then hint="[Y/n]"; else hint="[y/N]"; fi
        printf '%s %s ' "$1" "$hint" >&2
        read -r answer <"$TTY" || answer=""
        case "$answer" in
            [Yy]|[Yy][Ee][Ss]) return 0 ;;
            "") [ "$2" = y ] ;;
            *) return 1 ;;
        esac
    }

    inside_unit() {
        grep -q "/$UNIT_NAME" "$CGROUP_FILE" 2>/dev/null
    }

    [ "$(uname -s)" = Linux ] || die "rouseabout supports Linux only (systemd user services and /proc)"
    [ -n "${HOME:-}" ] || die "HOME is not set"

    # -- uninstall ----------------------------------------------------------------
    if [ "$UNINSTALL" = 1 ]; then
        if [ -f "$UNIT_FILE" ] && ! grep -q "$VENV/bin/python" "$UNIT_FILE"; then
            # Its configuration, state and hub login are that installation's too: all are kept.
            warn "$UNIT_FILE belongs to another installation: remove it with \`rouseabout service uninstall\`"
        elif [ -x "$VENV/bin/rouseabout" ]; then
            if [ "$PURGE" = 1 ]; then
                ask "Remove the service, the configuration, the state and the hub's login?" n || die "cancelled"
                # It refuses while a supervisor still runs: nothing is removed then.
                "$VENV/bin/rouseabout" service uninstall --purge --yes || die "nothing removed"
            elif [ -f "$UNIT_FILE" ]; then
                "$VENV/bin/rouseabout" service uninstall
            fi
        elif [ "$PURGE" = 1 ]; then
            ask "Remove the configuration, the state and the hub's login?" n || die "cancelled"
            rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/rouseabout"
            if [ -n "${XDG_RUNTIME_DIR:-}" ]; then
                rm -rf "$XDG_RUNTIME_DIR/rouseabout"
            else
                rm -rf "/tmp/rouseabout-$(id -u)"
            fi
            hub_state="${XDG_STATE_HOME:-$HOME/.local/state}/rouseabout"
            if [ -d "$hub_state" ]; then
                chmod -R u+w "$hub_state"  # the hub's folder is read-only
                rm -rf "$hub_state"
            fi
        fi
        link="$BIN_DIR/rouseabout"
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$VENV/bin/rouseabout" ]; then
            rm -f "$link"
            say "removed $link"
        fi
        if [ -f "$COMPLETION_FILE" ]; then
            rm -f "$COMPLETION_FILE"
            say "removed $COMPLETION_FILE"
        fi
        # Only what this script installed: with XDG_DATA_HOME = XDG_STATE_HOME, the folder also
        # holds the hub's data.
        if [ -d "$VENV" ]; then
            rm -rf "$VENV"
            say "removed $VENV"
        fi
        rmdir "$APP_DIR" 2>/dev/null || true
        say "rouseabout uninstalled"
        exit 0
    fi

    # -- checks -------------------------------------------------------------------
    python_ok() {
        "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null
    }

    PYTHON="${ROUSEABOUT_PYTHON:-}"
    if [ -n "$PYTHON" ]; then
        python_ok "$PYTHON" || die "$PYTHON is not Python 3.11 or newer"
    else
        for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
            if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
                PYTHON="$candidate"
                break
            fi
        done
        [ -n "$PYTHON" ] || die "Python 3.11 or newer is required (set ROUSEABOUT_PYTHON to use another one)"
    fi

    # The checkout this script belongs to: its pinned build requirements are used for any source.
    here=$(dirname -- "$0")
    if [ ! -f "$0" ] || [ ! -f "$here/requirements/build.txt" ] || ! grep -qs '^name = "rouseabout"' "$here/pyproject.toml"; then
        die "run install.sh from a checkout of rouseabout (git clone, then sh rouseabout/install.sh)"
    fi
    here=$(CDPATH='' cd -- "$here" && pwd)
    BUILD_REQUIREMENTS="$here/requirements/build.txt"
    [ -n "$SOURCE" ] || SOURCE="$here"
    case "$SOURCE" in
        git+*) command -v git >/dev/null 2>&1 || die "git is required to install from $SOURCE" ;;
    esac
    command -v systemctl >/dev/null 2>&1 || warn "systemctl not found: the service cannot be installed"
    command -v claude >/dev/null 2>&1 || warn "claude not found in PATH: install Claude Code and log in first"

    # -- install ------------------------------------------------------------------
    say "installing rouseabout from $SOURCE"
    mkdir -p "$APP_DIR"
    if [ ! -x "$VENV/bin/python" ] || ! python_ok "$VENV/bin/python"; then
        rm -rf "$VENV"
        if ! "$PYTHON" -m venv "$VENV" 2>/dev/null; then
            rm -rf "$VENV"
            command -v uv >/dev/null 2>&1 || die "cannot create a virtual environment: install python3-venv (or uv)"
            uv venv --quiet --no-python-downloads --python "$PYTHON" "$VENV"
        fi
    fi
    # The build backend: exact versions checked by hash, wheels only (no setup code runs).
    # The build then uses it (--no-build-isolation) instead of fetching the latest one.
    # Reinstall every time: the same version number can come from another commit or tag.
    pip="$VENV/bin/pip"
    if [ -x "$pip" ]; then
        PIP_DISABLE_PIP_VERSION_CHECK=1 "$pip" install --quiet --require-hashes --only-binary :all: -r "$BUILD_REQUIREMENTS"
        PIP_DISABLE_PIP_VERSION_CHECK=1 "$pip" install --quiet --no-build-isolation --no-deps --force-reinstall "$SOURCE"
    else
        uv pip install --quiet --python "$VENV/bin/python" --require-hashes --only-binary :all: -r "$BUILD_REQUIREMENTS"
        uv pip install --quiet --python "$VENV/bin/python" --no-build-isolation --no-deps --reinstall "$SOURCE"
    fi
    version=$("$VENV/bin/rouseabout" --version)

    mkdir -p "$BIN_DIR"
    ln -sf "$VENV/bin/rouseabout" "$BIN_DIR/rouseabout"
    mkdir -p "$(dirname -- "$COMPLETION_FILE")"
    "$VENV/bin/rouseabout" completion bash >"$COMPLETION_FILE"
    say "installed $version: $BIN_DIR/rouseabout (bash completion: $COMPLETION_FILE)"
    in_path=no
    case ":$PATH:" in
        *":$BIN_DIR:"*) in_path=yes ;;
    esac
    [ "$in_path" = yes ] || warn "$BIN_DIR is not in PATH: add it to your shell profile"

    # -- service ------------------------------------------------------------------
    if [ "$SERVICE" = 1 ] && command -v systemctl >/dev/null 2>&1; then
        if [ -f "$UNIT_FILE" ]; then
            if ! grep -q "$VENV/bin/python" "$UNIT_FILE"; then
                warn "the service runs another installation; switch it with: $BIN_DIR/rouseabout service install"
            elif ask "Restart the service on the new version? Work in progress in its sessions is interrupted." n; then
                if inside_unit; then
                    say "restarting the service: this session is served by it and will disconnect, then reattach"
                    systemctl --user --no-block restart "$UNIT_NAME"
                else
                    systemctl --user restart "$UNIT_NAME"
                    say "service restarted"
                fi
            else
                say "service not restarted: run \`systemctl --user restart $UNIT_NAME\` when convenient"
            fi
        elif ask "Install and start the rouseabout user service now?" y; then
            "$VENV/bin/rouseabout" service install
        else
            say "service not installed: run \`rouseabout service install\` when ready"
        fi
    fi

    say ""
    "$VENV/bin/rouseabout" doctor || true
}

main "$@"
