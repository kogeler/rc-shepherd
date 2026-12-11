# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Start any of your Claude Code projects from the Claude app: the hub and the servers it starts."""

from pathlib import Path

# The single source is the .version file at the repository root. The wheel and the
# standalone executable carry a copy next to this file; a source checkout (and an
# editable install) reads the root one.
_HERE = Path(__file__).resolve().parent


def read_version(candidates: tuple[Path, ...] = (_HERE / ".version", _HERE.parents[1] / ".version")) -> str:
    for candidate in candidates:
        try:
            return candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return "unknown"


__version__ = read_version()
