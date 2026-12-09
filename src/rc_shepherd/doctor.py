"""`rc-shepherd doctor`: checks that the setup can work unattended."""

from __future__ import annotations

import json
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

from rc_shepherd import procscan
from rc_shepherd.config import Config, UnsafeStateDir, private_dir
from rc_shepherd.discovery import DiscoveryError, discover
from rc_shepherd.service import UNIT_NAME, path_problems, unit_path, unit_path_env
from rc_shepherd.supervisor import LOGIN_ERROR

SERVER_MEMORY = 200 * 2**20  # rough resident size of an idle Remote Control server


def _run(run, argv: list[str]):
    try:
        return run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


def checks(cfg: Config, env: dict[str, str], run=subprocess.run, which=shutil.which,
           proc_root: Path = Path("/proc")) -> list[tuple[str, str]]:
    """List of (level, message) with level in ok / warning / error."""
    results: list[tuple[str, str]] = [("ok", f"configuration: {cfg.paths.config_file}"
                                       + ("" if cfg.paths.config_file.exists() else " (not found, using defaults)"))]
    claude = which(cfg.supervisor.claude_bin)
    if claude is None:
        results.append(("error", f"claude binary not found: {cfg.supervisor.claude_bin}"))
    else:
        version = _run(run, [claude, "--version"])
        results.append(("ok", f"claude: {claude} ({version.stdout.strip() or 'unknown version'})"))
        auth = _run(run, [claude, "auth", "status"])
        try:
            logged_in = json.loads(auth.stdout).get("loggedIn") is True
        except (ValueError, AttributeError):
            logged_in = False
        results.append(("ok", "logged in to Claude") if logged_in else
                       ("error", "not logged in: run `claude` then /login"))
    # Options that run code or change what sessions may do: list them so that a change is noticed.
    sup = cfg.supervisor
    if sup.claude_bin != "claude":
        results.append(("warning", f"claude_bin is {sup.claude_bin}: make sure it is Claude Code"))
    if sup.on_failure:
        results.append(("warning", f"on_failure runs a command, outside Claude's permission checks: {sup.on_failure}"))

    linger = _run(run, ["loginctl", "show-user", env.get("USER", ""), "-p", "Linger", "--value"])
    results.append(("ok", "lingering enabled") if linger.stdout.strip() == "yes" else
                   ("warning", "lingering is off: the service stops at logout (sudo loginctl enable-linger $USER)"))
    active = _run(run, ["systemctl", "--user", "is-active", UNIT_NAME])
    results.append(("ok", "service active") if active.stdout.strip() == "active" else
                   ("warning", f"service not active ({active.stdout.strip() or 'unknown'}): "
                               + "rc-shepherd service install"))
    try:
        unit = unit_path(env).read_text(encoding="utf-8")
    except OSError:
        unit = ""
    # Written before -P was added (an upgrade with install.sh keeps it); a standalone executable needs none.
    if '"-m" "rc_shepherd"' in unit and '"-P"' not in unit:
        results.append(("warning", "the service unit lets Python import modules from your home folder: "
                                   "rewrite it with rc-shepherd service install"))
    unit_env = unit_path_env(unit)  # where servers and their sessions look programs up
    for problem in path_problems(unit_env) if unit_env else []:
        results.append(("warning", f"service PATH: {problem}: rc-shepherd service install --path to fix"))

    try:
        candidates = discover(cfg)
    except DiscoveryError as exc:
        results.append(("error", str(exc)))
        return results
    served = [c for c in candidates if c.serve]
    results.append(("ok" if served else "warning", f"{len(served)} project(s) to serve"))
    for c in candidates:
        if not c.serve and cfg.entry_for(c.path) is not None and c.reason != "disabled in config":
            results.append(("warning", f"declared project skipped: {c.path} ({c.reason})"))
    for c in served:
        opts = c.options
        if opts.permission_mode == "bypassPermissions":
            results.append(("warning", f"{c.name}: bypassPermissions is enabled (allow_bypass = true)"))
        if opts.extra_args:
            results.append(("warning", f"{c.name}: extra_args passed to claude: {shlex.join(opts.extra_args)}"))
        if opts.env:
            names = ", ".join(name for name, _ in opts.env)  # not the values: they may be secrets
            results.append(("warning", f"{c.name}: env sets {names} for the server and its sessions"))
            env_path = dict(opts.env).get("PATH")  # replaces the unit's PATH: check it the same way
            for problem in path_problems(env_path) if env_path else []:
                results.append(("warning", f"{c.name}: env PATH: {problem}"))
        if opts.settings:
            results.extend(_check_settings(Path(opts.settings).expanduser(), c, served))

    try:
        state = _state(cfg)
    except UnsafeStateDir as exc:
        results.append(("error", str(exc)))
        state = {}
    for p in state.get("projects", []):
        if p.get("outdated"):
            hint = ("restarts once its sessions are idle" if cfg.supervisor.restart_on_update == "idle"
                    else f"rc-shepherd restart {p['name']}")
            results.append(("warning", f"{p['name']}: runs an older Claude Code ({p.get('claude_version')}): {hint}"))
        if p.get("last_error") == LOGIN_ERROR:
            results.append(("error", f"{p['name']}: {LOGIN_ERROR}"))
    external = procscan.find_external_servers({c.path for c in served}, _supervisor_pid(state), proc_root)
    for path, pid in sorted(external.items()):
        results.append(("ok", f"{path.name}: served by a Remote Control outside the service (pid {pid})"))

    available = procscan.mem_available(proc_root)
    if available is not None:
        needed = len(served) * SERVER_MEMORY + cfg.supervisor.min_free_memory
        level = "ok" if available >= needed else "warning"
        results.append((level, f"memory: {available // 2**20} MiB available, about {needed // 2**20} MiB needed"))
    return results


def _state(cfg: Config) -> dict:
    private_dir(cfg.paths.state_file.parent)  # UnsafeStateDir is an OSError: check it first
    try:
        state = json.loads(cfg.paths.state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _supervisor_pid(state: dict) -> int:
    try:
        return int(state["pid"])
    except (KeyError, ValueError, TypeError):
        return -1


def _check_settings(settings: Path, candidate, served) -> list[tuple[str, str]]:
    name = candidate.name
    if not settings.is_file():
        return [("error", f"{name}: settings file not found: {settings}")]
    out = [("warning", f"{name}: settings file {settings} applies to every session (hooks, permissions)")]
    for other in served:
        if settings.is_relative_to(other.path):
            out.append(("warning", f"{name}: settings file is inside {other.path}, sessions can edit it"))
    if settings.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        out.append(("warning", f"{name}: settings file is writable by other users: {settings}"))
    return out


def report(results: list[tuple[str, str]], out) -> int:
    icons = {"ok": "✓", "warning": "!", "error": "✗"}
    for level, message in results:
        print(f"{icons[level]} {message}", file=out)
    return 1 if any(level == "error" for level, _ in results) else 0
