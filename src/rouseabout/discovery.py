# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Find the projects to serve and explain why the others are skipped."""

from __future__ import annotations

import fnmatch
import itertools
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from rouseabout.config import Config, ServerOptions

UNTRUSTED = "untrusted"  # the reason starts with it
HOME_REASON = "home folder: Claude Code never saves its trust, so Remote Control cannot run there"
OWN_REASON = "rouseabout's own folder"


class DiscoveryError(Exception):
    """Claude's state could not be read; callers keep their current projects."""


# States: "open" (started on request, served), "available" (can be started) or "skip".
ELIGIBLE_STATES = ("open", "available")


@dataclass
class Candidate:
    path: Path
    serve: bool
    reason: str
    last_activity: float | None = None
    options: ServerOptions | None = None
    state: str = ""
    label: str = ""

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def eligible(self) -> bool:
        return self.state in ELIGIBLE_STATES


def labels(paths: list[Path], among: list[Path] | None = None) -> dict[Path, str]:
    """The shortest trailing part of each path that no other path of `among` ends with.

    `api` names ~/projects/work/api unless another project is called `api`; then
    `work/api` does. `among` defaults to `paths`.
    """
    among = paths if among is None else among
    found = {}
    for path in paths:
        others = [o for o in among if o != path]
        size = next((n for n in range(1, len(path.parts))
                     if not any(o.parts[-n:] == path.parts[-n:] for o in others)), None)
        found[path] = "/".join(path.parts[-size:]) if size else str(path)
    return found


def encode_project_path(path: str) -> str:
    """Name of the folder where Claude Code stores a project's transcripts."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def last_activity(cfg: Config, path: Path, root: Path | None = None) -> float | None:
    """When a transcript of the folder last changed, its sessions' subagents' included (Claude Code
    keeps those in <session>/subagents/, and the session's own is silent while they work); `root`
    is where Claude Code keeps them (the person's configuration unless given: the hub has its own)."""
    folder = (root or cfg.paths.transcripts_root) / encode_project_path(str(path))
    times = []
    for transcript in itertools.chain(folder.glob("*.jsonl"), folder.glob("*/subagents/*.jsonl")):
        try:
            times.append(transcript.stat().st_mtime)
        except OSError:
            continue
    return max(times) if times else None


def match_pattern(pattern: str, path: Path, home: Path) -> bool:
    if "/" in pattern or pattern.startswith("~"):
        if pattern == "~" or pattern.startswith("~/"):
            pattern = str(home) + pattern[1:]
        return fnmatch.fnmatchcase(str(path), pattern)
    return fnmatch.fnmatchcase(path.name, pattern)


def _first_match(patterns: list[str], path: Path, home: Path) -> str | None:
    return next((p for p in patterns if match_pattern(p, path, home)), None)


def _under_root(path: Path, roots: list[Path], depth: int, min_depth: int = 0) -> bool:
    """A root or a folder below it, `min_depth` to `depth` levels down (0 = any), outside hidden folders.

    Hidden folders hold tool state, such as the git worktrees Claude Code creates under
    `.claude/worktrees`: their sessions belong to the project above them.
    """
    for root in roots:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        deep_enough = min_depth <= len(parts) and (depth == 0 or len(parts) <= depth)
        if deep_enough and not any(p.startswith(".") for p in parts):
            return True
    return False


def _scan_roots(roots: list[Path], depth: int, min_depth: int = 0) -> set[Path]:
    """The folders `min_depth` to `depth` levels below the roots (a root itself at level 0). A folder
    reached twice (through a symbolic link) is walked once."""
    level = [r for r in roots if r.is_dir()]
    found: set[Path] = set(level) if min_depth == 0 else set()
    walked: set[str] = set()
    for current in range(1, depth + 1):
        nxt = []
        for folder in level:
            real = os.path.realpath(folder)
            if real in walked:
                continue
            walked.add(real)
            try:
                children = [c for c in folder.iterdir() if c.is_dir() and not c.name.startswith(".")]
            except OSError:
                continue
            if current >= min_depth:
                found.update(children)
            nxt.extend(children)
        level = nxt
    return found


def load_trusted(cfg: Config) -> dict[str, dict]:
    try:
        data = json.loads(cfg.paths.claude_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DiscoveryError(f"cannot read {cfg.paths.claude_json}: {exc}") from exc
    if not isinstance(data, dict):
        raise DiscoveryError(f"{cfg.paths.claude_json} is not a JSON object")
    projects = data.get("projects", {})  # none yet: Claude Code trusts no folder
    if not isinstance(projects, dict):
        raise DiscoveryError(f"{cfg.paths.claude_json} has a broken projects table")
    return projects


def is_trusted(cfg: Config, path: Path) -> bool:
    """True when Claude Code saved the folder's trust; False also when ~/.claude.json cannot be read."""
    try:
        entry = load_trusted(cfg).get(str(path))
    except DiscoveryError:
        return False
    return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True


def in_scope(cfg: Config, path: Path) -> bool:
    """True when discovery can see the folder: below a root, at an allowed depth."""
    d = cfg.discovery
    return _under_root(path, d.roots, d.depth, d.min_depth)


def _excluded(cfg: Config, path: Path) -> str | None:
    """Why the folder can never be a project, wherever it is reached from (also through a link)."""
    paths = cfg.paths
    if path == paths.home:
        return HOME_REASON
    if path.is_relative_to(paths.data_dir) or path.is_relative_to(paths.state_file.parent):
        return OWN_REASON
    pattern = _first_match(cfg.discovery.deny, path, paths.home)
    return f"deny: {pattern}" if pattern else None


def _skip_reason(cfg: Config, path: Path, trusted: bool) -> str | None:
    """Why a folder found under the roots cannot be started, or None."""
    d, home = cfg.discovery, cfg.paths.home
    # The server runs in the folder a symbolic link leads to: the rules apply to that one too.
    real = Path(os.path.realpath(path))
    if why := _excluded(cfg, path):
        return why
    if real != path and (why := _excluded(cfg, real)):
        return f"a symbolic link to {real}: {why}"
    if d.allow and not all(_first_match(d.allow, p, home) for p in (path, real)):
        return "not in allow list"
    if not path.is_dir():
        return "missing directory"
    if d.project_marker and not os.path.lexists(path / d.project_marker):
        return f"no {d.project_marker} entry"
    if not trusted:
        return f"{UNTRUSTED}: run `rouseabout trust {shlex.quote(str(path))}` in a terminal"
    return None


def discover(cfg: Config, opened: frozenset[Path] | set[Path] = frozenset()) -> list[Candidate]:
    """Every project found under the roots, sorted by path: open, available or skipped (with the reason).

    `opened` is the supervisor's open set (open.json). The hub folder is never a candidate,
    and no project is labelled like it: a project called `hub` gets a longer label.
    """
    d = cfg.discovery
    known = load_trusted(cfg)
    # Claude's own list of projects; a finite depth also walks the roots, so that `list`
    # shows folders Claude does not know yet (and why they cannot be started).
    paths = {Path(k) for k in known if _under_root(Path(k), d.roots, d.depth, d.min_depth)}
    if d.depth:
        paths |= _scan_roots(d.roots, d.depth, d.min_depth)
    paths = {p for p in paths if _excluded(cfg, p) != OWN_REASON}

    candidates = []
    for path in sorted(paths):
        activity = last_activity(cfg, path)
        trusted = isinstance(known.get(str(path)), dict) and known[str(path)].get("hasTrustDialogAccepted") is True
        reason = _skip_reason(cfg, path, trusted)
        if reason:
            candidates.append(Candidate(path, False, reason, activity, state="skip"))
        elif path in opened:
            candidates.append(Candidate(path, True, "started", activity, cfg.defaults, state="open"))
        else:
            candidates.append(Candidate(path, False, "", activity, cfg.defaults, state="available"))

    names = labels([c.path for c in candidates], [c.path for c in candidates if c.eligible] + [cfg.paths.hub_dir])
    for candidate in candidates:
        candidate.label = names[candidate.path]
        if candidate.state == "available":
            candidate.reason = f"available: rouseabout open {shlex.quote(candidate.label)}"
    return candidates
