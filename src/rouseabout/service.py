# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""systemd user service management."""

from __future__ import annotations

import grp
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

UNIT_NAME = "rouseabout.service"
IDENTIFIER = "rouseabout"
# Sessions run inside the unit too: their own programs (sudo, docker...) log under other
# names, which `service logs` leaves out.
OWN_IDENTIFIERS = (IDENTIFIER,)
CONFIG_EXIT = 78  # EX_CONFIG: systemd must not restart on an invalid configuration


def _quote(value: str, command: bool = False) -> str:
    """A double-quoted systemd value: % starts a specifier everywhere, $ a variable in commands."""
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + (value.replace("$", "$$") if command else value) + '"'


def _unquote(value: str) -> str:
    """The inside of a value written by _quote (without the command escaping)."""
    return re.sub(r'\\(.)|%%', lambda m: m.group(1) or "%", value)


def unit_path_env(unit: str) -> str | None:
    """The PATH set by a unit that render_unit wrote, or None."""
    for line in unit.splitlines():
        if line.startswith('Environment="PATH=') and line.endswith('"'):
            return _unquote(line[len('Environment="PATH='):-1])
    return None


def own_group(uid: int) -> int | None:
    """The user's private group: named after the user and listing no other member (None when there is none)."""
    try:
        user = pwd.getpwuid(uid)
        group = grp.getgrgid(user.pw_gid)
    except KeyError:
        return None
    return group.gr_gid if group.gr_name == user.pw_name and set(group.gr_mem) <= {user.pw_name} else None


def _unsafe_folder(path: Path, uid: int, gid: int | None) -> tuple[Path, str] | None:
    """The folder through which someone other than root or the user could put a program in `path`, and why."""
    below = False  # whether the folder checked holds an existing one on the way to `path`
    for folder in (path, *path.parents):
        try:
            st = os.lstat(folder)
        except OSError:
            continue  # missing: whoever can write the first existing folder above can create it
        if st.st_uid not in (0, uid):
            return folder, f"belongs to another user (uid {st.st_uid})"
        if stat.S_ISLNK(st.st_mode):  # its target is checked through realpath(); replacing it takes the parent
            below = True
            continue
        open_to_others = st.st_mode & stat.S_IWOTH or (st.st_mode & stat.S_IWGRP and st.st_gid != gid)
        # A sticky folder (/tmp) lets others create entries, but not rename the ones below that are ours.
        if open_to_others and not (below and st.st_mode & stat.S_ISVTX):
            return folder, "is writable by other users"
        below = True
    return None


def path_problems(path_env: str, uid: int | None = None, gid: int | None = None) -> list[str]:
    """PATH entries through which someone else could choose the programs that servers and sessions run."""
    uid = os.getuid() if uid is None else uid
    gid = own_group(uid) if gid is None else gid
    problems = []
    for entry in dict.fromkeys(path_env.split(":")):
        if not entry:
            problems.append("an empty entry looks programs up in the current folder")
        elif not entry.startswith("/"):
            problems.append(f"{entry} is relative: programs are looked up from the current folder")
        else:
            # The folder as written, then the one it leads to through symbolic links (realpath: no error on loops).
            real = Path(os.path.realpath(entry))
            found = (_unsafe_folder(f, uid, gid) for f in dict.fromkeys((Path(entry), real)))
            unsafe = next((u for u in found if u), None)
            if unsafe:
                folder, why = unsafe
                problems.append(f"{entry} {why}" if folder == Path(entry) else f"{entry}: {folder} {why}")
    return problems


def unit_path(env: dict[str, str]) -> Path:
    base = env.get("XDG_CONFIG_HOME") or str(Path(env["HOME"]) / ".config")
    return Path(base) / "systemd" / "user" / UNIT_NAME


def installed_path(env: dict[str, str]) -> str | None:
    """The PATH of the installed unit (where the service looks Claude Code up), or None."""
    try:
        return unit_path_env(unit_path(env).read_text(encoding="utf-8"))
    except OSError:
        return None


def own_command(python: str = sys.executable, frozen: bool = getattr(sys, "frozen", False)) -> list[str]:
    """How the service starts this rouseabout: the standalone executable itself, or Python."""
    if frozen:
        return [python]
    # -P: with -m, Python would put the working folder (%h) first in sys.path, so a stray
    # ~/json.py or ~/rouseabout/ would be imported into the supervisor.
    return [python, "-P", "-m", "rouseabout"]


_UV_BUCKET = re.compile(r"(archive|environments)-v\d+")  # where uv's cache keeps the environments it runs


def cache_folder(program: str, env: dict[str, str]) -> Path | None:
    """The cache folder holding `program`, or None. `uvx rouseabout` and `pipx run rouseabout` run from
    an environment in a cache, which cleaning it or the next version removes: a unit running it would
    then fail at every start. The path as written: uvx's python links to an interpreter kept elsewhere."""
    path = Path(os.path.abspath(program))
    caches = [Path(env.get("XDG_CACHE_HOME") or Path(env.get("HOME") or Path.home()) / ".cache")]
    if env.get("UV_CACHE_DIR"):
        caches.append(Path(env["UV_CACHE_DIR"]))
    found = next((cache for cache in caches if path.is_relative_to(cache)), None)
    for index, part in enumerate(path.parts if found is None else ()):
        if part == ".cache":  # e.g. pipx's own ~/.local/share/pipx/.cache
            return Path(*path.parts[:index + 1])
        if _UV_BUCKET.fullmatch(part):  # uv's cache wherever it is (uvx --cache-dir, uvx --no-cache)
            return Path(*path.parts[:index])
    return found


WATCHDOG_SEC = 120


def render_unit(command: list[str], path_env: str, config: Path | None = None) -> str:
    exec_start = list(command)
    if config is not None:
        exec_start += ["--config", str(config)]
    exec_start.append("run")
    return "\n".join([
        "[Unit]",
        "Description=rouseabout: the hub and the Claude Code Remote Control servers it starts",
        "After=network-online.target",
        "Wants=network-online.target",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        # The supervisor reports readiness and then pings the watchdog every second: a hung
        # supervisor is restarted with its servers. `all`: the standalone executable's Python
        # runs as a child of its one-file bootloader, which is the main process.
        "Type=notify",
        "NotifyAccess=all",
        f"WatchdogSec={WATCHDOG_SEC}",
        "WorkingDirectory=%h",
        f"Environment={_quote('PATH=' + path_env)}",
        "Environment=PYTHONUNBUFFERED=1",
        "ExecStart=" + " ".join(_quote(a, command=True) for a in exec_start),
        f"SyslogIdentifier={IDENTIFIER}",
        "ExecReload=/bin/kill -HUP $MAINPID",
        "KillMode=mixed",
        "TimeoutStopSec=30",
        "Restart=always",  # also after a clean exit: restart_hub stops the supervisor so that it starts again
        "RestartSec=15",
        f"RestartPreventExitStatus={CONFIG_EXIT}",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def _systemctl(run, *args: str) -> int:
    return run(["systemctl", "--user", *args]).returncode


def inside_unit(cgroup_file: Path = Path("/proc/self/cgroup")) -> bool:
    """True when this process runs inside the service (e.g. from a session it serves)."""
    try:
        return f"/{UNIT_NAME}" in cgroup_file.read_text()
    except OSError:
        return False


def install(env: dict[str, str], out, run=subprocess.run, command: list[str] | None = None,
            path_env: str | None = None, config: Path | None = None, start: bool = True,
            cgroup_file: Path = Path("/proc/self/cgroup")) -> int:
    command = command or own_command()
    cache = cache_folder(command[0], env)
    if cache is not None:  # refused: the unit would break at the next cache cleaning, long after this
        print(f"this rouseabout runs from a cache ({cache}): the service would stop starting once that cache "
              "is cleaned. Install it to stay (uv tool install rouseabout, or pipx install rouseabout), then "
              "run `rouseabout service install` from there", file=out)
        return 1
    target = unit_path(env)
    target.parent.mkdir(parents=True, exist_ok=True)
    path_env = path_env or env.get("PATH", "/usr/bin:/bin")
    target.write_text(render_unit(command, path_env, config), encoding="utf-8")
    print(f"wrote {target}", file=out)
    for problem in path_problems(path_env):
        print(f"warning: PATH: {problem}; set a safe one with --path", file=out)
    if _systemctl(run, "daemon-reload"):
        print("systemctl daemon-reload failed", file=out)
        return 1
    if _systemctl(run, "enable", UNIT_NAME):
        print("systemctl enable failed", file=out)
        return 1
    linger = run(["loginctl", "show-user", env.get("USER", ""), "-p", "Linger", "--value"],
                 capture_output=True, text=True)
    if linger.returncode != 0 or linger.stdout.strip() != "yes":
        print("warning: lingering is off, the service stops when you log out. "
              "Enable it with: sudo loginctl enable-linger \"$USER\"", file=out)
    if not start:
        print("service installed", file=out)
        return 0
    if inside_unit(cgroup_file):
        # Restarting the unit kills every process in it, this command included:
        # report first, then queue the restart without waiting for it.
        print("service installed; restarting it now: this session is served by it and will "
              "disconnect, then reattach", file=out, flush=True)
        return _systemctl(run, "--no-block", "restart", UNIT_NAME)
    if _systemctl(run, "restart", UNIT_NAME):
        print("systemctl restart failed", file=out)
        return 1
    print("service installed and started", file=out)
    return 0


def uninstall(env: dict[str, str], out, run=subprocess.run,
              cgroup_file: Path = Path("/proc/self/cgroup")) -> int:
    """Stop, disable and remove the unit; 1 when systemctl failed (the service may still run)."""
    inside = inside_unit(cgroup_file)
    target = unit_path(env)
    if not inside and not target.exists():
        print("the service is not installed", file=out)
        return 0
    failed = _systemctl(run, "disable", UNIT_NAME) if inside else _systemctl(run, "disable", "--now", UNIT_NAME)
    if failed:
        print("systemctl disable failed: the service may still run (rouseabout service status)", file=out)
    if target.exists():
        target.unlink()
        print(f"removed {target}", file=out)
    if _systemctl(run, "daemon-reload"):
        print("systemctl daemon-reload failed", file=out)
        failed = 1
    if inside:
        print("service uninstalled; stopping it now: this session is served by it and will end",
              file=out, flush=True)
        return _systemctl(run, "--no-block", "stop", UNIT_NAME) or (1 if failed else 0)
    print("service uninstalled", file=out)
    return 1 if failed else 0


def purge(folders: list[Path], out) -> None:
    """Remove the folders that exist (`uninstall --purge`)."""
    for folder in folders:
        if folder.is_symlink():  # e.g. a configuration kept in a dotfiles repository: only the link goes
            folder.unlink()
            print(f"removed {folder} (a symbolic link: what it points to is kept)", file=out)
        elif folder.exists():
            for parent, _dirs, _files in os.walk(folder):  # the hub folder is read-only
                os.chmod(parent, 0o700)
            shutil.rmtree(folder)
            print(f"removed {folder}", file=out)


def passthrough(command: str, follow: bool, run=subprocess.run, everything: bool = False) -> int:
    if command == "status":
        return run(["systemctl", "--user", "--no-pager", "status", UNIT_NAME]).returncode
    args = ["journalctl", "--user", "-u", UNIT_NAME, "--no-pager", "-n", "200"]
    if not everything:
        for identifier in OWN_IDENTIFIERS:
            args += ["-t", identifier]
    if follow:
        args.append("-f")
    return run(args).returncode
