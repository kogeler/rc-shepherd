# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""The open set (the projects started on request) and how a project argument is resolved."""

from __future__ import annotations

import json
import os
from pathlib import Path

from rouseabout.config import private_dir
from rouseabout.discovery import Candidate, labels

__all__ = ["ResolveError", "labels", "load_open", "match", "open_file", "resolve", "save_open"]


class ResolveError(ValueError):
    """A project argument names no project, or several."""


def open_file(state_file: Path) -> Path:
    """open.json, next to state.json: it survives a service restart, not a reboot."""
    return state_file.parent / "open.json"


def load_open(path: Path) -> dict[Path, float]:
    """Opened projects and the wall time each was opened or last refreshed; {} when missing or broken."""
    if not private_dir(path.parent):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {Path(k): float(v) for k, v in data.items()
            if Path(k).is_absolute() and isinstance(v, (int, float)) and not isinstance(v, bool)}


def save_open(path: Path, entries: dict[Path, float]) -> None:
    private_dir(path.parent, create=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({str(k): v for k, v in sorted(entries.items())}, f, indent=2)
    tmp.replace(path)


def _as_path(arg: str, home: Path, cwd: Path, paths: list[Path]) -> Path | None:
    """The folder `arg` names, when it is one: as written, else with symbolic links resolved."""
    path = home / arg[2:] if arg == "~" or arg.startswith("~/") else cwd / arg
    if not path.is_dir():
        return None
    plain = Path(os.path.abspath(path))
    return plain if plain in paths else path.resolve()


def _looks_like_path(arg: str) -> bool:
    return arg.startswith(("/", "~", "./", "../")) or arg in (".", "..")


def match(arg: str, paths: list[Path], home: Path, cwd: Path) -> list[Path]:
    """The paths `arg` names: a folder (/..., ~/..., ./..., ../...) or their last components (api,
    work/api). A name means the same from any folder: one that names several paths names them all."""
    if _looks_like_path(arg):
        folder = _as_path(arg, home, cwd, paths)
        return [folder] if folder in paths else []
    tail = tuple(part for part in arg.split("/") if part)
    if not tail:
        return []
    return [p for p in paths if p.parts[-len(tail):] == tail]


def resolve(arg: str, candidates: list[Candidate], home: Path, cwd: Path | None = None) -> Candidate:
    """The one eligible candidate `arg` names; ResolveError explains why there is none."""
    found = match(arg, [c.path for c in candidates], home, cwd or Path.cwd())
    chosen = [c for c in candidates if c.path in found]
    eligible = [c for c in chosen if c.eligible]
    if len(eligible) > 1:
        raise ResolveError(f"{arg} names several projects: {', '.join(c.label for c in eligible)}")
    if eligible:
        return eligible[0]
    if not chosen:
        raise ResolveError(f"unknown project: {arg} (see `rouseabout list`)")
    raise ResolveError("; ".join(f"{c.path} cannot be started: {c.reason}" for c in chosen))
