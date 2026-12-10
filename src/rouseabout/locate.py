# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Find the Claude Code executable the same way everywhere: servers, the hub, login, doctor.

The service has no shell: it only knows the PATH written into its unit by `service install`
(the PATH of the shell it was run from). Claude Code's own installers also put it in fixed
places, which are looked at when the PATH does not have it. A login shell is never run to
learn a PATH: that would run the person's shell start-up files at every start.
"""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

# Where Claude Code's installers put `claude`, below the home folder: the native installer,
# and the older "local" install (`claude migrate-installer`).
KNOWN_PLACES = (".local/bin", ".claude/local")
VERSION_TIMEOUT = 15


@dataclass(frozen=True)
class Claude:
    path: str  # absolute, as found (what is run)
    identity: tuple  # changes when Claude Code updates itself, also in place
    version: str  # from `claude --version`, "" when it could not be read

    def describe(self) -> str:
        return f"{self.path} ({self.version or 'unknown version'})"


class NotFound(LookupError):
    """No usable claude: what was searched and what was refused, to tell the person."""

    def __init__(self, claude_bin: str, searched: list[str], refused: list[str]):
        self.searched, self.refused = searched, refused
        hint = ("set supervisor.claude_bin to its absolute path, or run `rouseabout service install` from a shell "
                "where `claude` works (the service keeps that shell's PATH)")
        detail = f"; refused: {'; '.join(refused)}" if refused else ""
        super().__init__(f"Claude Code ({claude_bin}) not found in {', '.join(searched) or 'no folder'}{detail}: "
                         f"{hint}")


def _problem(path: str) -> str | None:
    """Why this file cannot be run as Claude Code, or None."""
    try:
        info = os.stat(path)  # follows symbolic links: the real executable counts
    except OSError:
        return "missing"
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        return "not an executable file"
    if info.st_uid not in (os.getuid(), 0):
        return f"{os.path.realpath(path)} belongs to another user"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return f"{os.path.realpath(path)} is writable by other users"
    return None


def find(claude_bin: str, path_env: str | None, home: Path) -> str:
    """The absolute path of the claude to run; NotFound says where it looked.

    An absolute `claude_bin` (or ~/...) is used as it is; a relative path is refused. A
    command name is looked up in the PATH's absolute entries, then in the installers' places
    below the home folder.
    """
    if claude_bin == "~" or claude_bin.startswith("~/"):
        claude_bin = str(home / claude_bin[2:])
    if "/" in claude_bin:
        if not os.path.isabs(claude_bin):  # what runs would depend on the folder it is run from
            raise NotFound(claude_bin, [], [f"{claude_bin}: a relative path (use an absolute one)"])
        folders, name = [os.path.dirname(claude_bin) or "/"], os.path.basename(claude_bin)
    else:
        folders = [d for d in (path_env or "").split(":") if os.path.isabs(d)]  # empty or relative: never
        folders += [str(home / place) for place in KNOWN_PLACES]
        name = claude_bin
    refused, seen = [], []
    for folder in folders:
        if folder in seen:
            continue
        seen.append(folder)
        candidate = os.path.join(folder, name)
        problem = _problem(candidate)
        if problem is None:
            return candidate
        if problem != "missing":
            refused.append(f"{candidate}: {problem}")
    raise NotFound(claude_bin, seen, refused)


def identity(path: str) -> tuple:
    """What changes when the executable is replaced: the file behind the path, its inode, size and time."""
    real = os.path.realpath(path)
    info = os.stat(real)
    return real, info.st_ino, info.st_size, info.st_mtime_ns


def version(path: str, env: dict[str, str], run=subprocess.run) -> str:
    """The first word of `claude --version` ("2.1.341"), or "" when it cannot be read."""
    try:
        result = run([path, "--version"], env=env, capture_output=True, text=True, timeout=VERSION_TIMEOUT,
                     stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    words = (result.stdout or "").split()
    return words[0] if result.returncode == 0 and words else ""


class Locator:
    """find() plus the version, read again only when the executable changed."""

    def __init__(self, run=subprocess.run):
        self.run = run
        self.cached: Claude | None = None

    def __call__(self, claude_bin: str, env: dict[str, str], home: Path) -> Claude:
        path = find(claude_bin, env.get("PATH"), home)
        try:
            current = identity(path)
        except OSError as exc:  # replaced while looked at
            raise NotFound(claude_bin, [os.path.dirname(path)], [f"{path}: {exc}"]) from None
        if self.cached is None or self.cached.path != path or self.cached.identity != current:
            self.cached = Claude(path, current, version(path, env, self.run))
        return self.cached
