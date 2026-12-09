"""Linux /proc helpers: manual Remote Control servers and available memory."""

from __future__ import annotations

import os
from pathlib import Path

RC_SUBCOMMANDS = ("rc", "remote-control")
RC_FLAGS = ("--remote-control", "--rc")


def is_rc_command(argv: list[str]) -> bool:
    """True for `claude rc`, `claude remote-control` and `claude --remote-control`."""
    if not argv:
        return False
    exe = argv[0]
    if os.path.basename(exe) != "claude" and "/claude/versions/" not in exe:
        return False
    rest = argv[1:]
    if rest and rest[0] in RC_SUBCOMMANDS:
        return True
    return any(a in RC_FLAGS or a.startswith("--remote-control=") for a in rest)


def _read_proc(base: Path) -> tuple[list[str], str, int] | None:
    try:
        argv = (base / "cmdline").read_bytes().split(b"\0")
        cwd = os.readlink(base / "cwd")
        stat = (base / "stat").read_text()
    except OSError:
        return None
    ppid = int(stat.rsplit(")", 1)[1].split()[1])
    return [a.decode(errors="replace") for a in argv if a], cwd, ppid


def find_external_servers(paths: set[Path], own_pid: int, proc_root: Path = Path("/proc")) -> dict[Path, int]:
    """Remote Control servers running in `paths` that this supervisor did not start."""
    procs: dict[int, tuple[list[str], str, int]] = {}
    for entry in proc_root.iterdir():
        if entry.name.isdigit():
            info = _read_proc(entry)
            if info is not None:
                procs[int(entry.name)] = info

    def ours(pid: int) -> bool:
        seen = set()
        while pid > 1 and pid not in seen:
            if pid == own_pid:
                return True
            seen.add(pid)
            pid = procs[pid][2] if pid in procs else 0
        return False

    found: dict[Path, int] = {}
    wanted = {str(p): p for p in paths}
    for pid, (argv, cwd, _ppid) in sorted(procs.items()):
        if cwd in wanted and is_rc_command(argv) and not ours(pid):
            found.setdefault(wanted[cwd], pid)
    return found


EXECUTABLE_NAMES = {b"rc-shepherd", b"rc-shepherd-linux-amd64", b"rc-shepherd-linux-arm64"}


def is_supervisor(pid: object, proc_root: Path = Path("/proc")) -> bool:
    """True when `pid` runs rc-shepherd (guards against a stale state file and a reused pid)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        argv = (proc_root / str(pid) / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    # python -m rc_shepherd, the console script, or the standalone executable under its release name.
    return any(a == b"rc_shepherd" or a.rsplit(b"/", 1)[-1] in EXECUTABLE_NAMES for a in argv)


def children_of(pid: int, proc_root: Path = Path("/proc")) -> list[int]:
    """Direct children of `pid`: a Remote Control server's children are its sessions."""
    found = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        if int(stat.rsplit(")", 1)[1].split()[1]) == pid:
            found.append(int(entry.name))
    return sorted(found)


def cwd_of(pid: int, proc_root: Path = Path("/proc")) -> str | None:
    """Working folder of a process, or None when it cannot be read."""
    try:
        return os.readlink(proc_root / str(pid) / "cwd")
    except OSError:
        return None


def mem_available(proc_root: Path = Path("/proc")) -> int | None:
    """MemAvailable in bytes, or None when it cannot be read."""
    try:
        for line in (proc_root / "meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None
