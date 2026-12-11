# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Human-friendly durations ("90s", "5m", "30d") and sizes ("512MiB", "1GiB")."""

from __future__ import annotations

import math
import re

_DURATION = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_SIZE = {"": 1, "b": 1, "k": 1000, "kb": 1000, "kib": 1024, "m": 1000**2, "mb": 1000**2,
         "mib": 1024**2, "g": 1000**3, "gb": 1000**3, "gib": 1024**3}
_NUMBER_UNIT = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")


def parse_duration(value: object) -> float:
    """Seconds for 90, "90s", "5m", "1.5h", "30d"... Raises ValueError."""
    if isinstance(value, bool):
        raise TypeError("expected a duration such as \"60s\", got a boolean")
    seconds = None
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str):
        match = _NUMBER_UNIT.match(value)
        if match and match.group(2).lower() in _DURATION:
            seconds = float(match.group(1)) * _DURATION[match.group(2).lower()]
    if seconds is None:
        raise ValueError(f"invalid duration {value!r} (use e.g. \"60s\", \"5m\", \"30d\")")
    if not math.isfinite(seconds):  # TOML has nan and inf: no deadline can be computed from them
        raise ValueError(f"invalid duration {value!r}: must be a finite number")
    return seconds


def parse_size(value: object) -> int:
    """Bytes for 0, "512MiB", "1GiB", "2G"... Raises ValueError."""
    if isinstance(value, bool):
        raise TypeError("expected a size such as \"1GiB\", got a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        match = _NUMBER_UNIT.match(value)
        if match and match.group(2).lower() in _SIZE:
            return int(float(match.group(1)) * _SIZE[match.group(2).lower()])
    raise ValueError(f"invalid size {value!r} (use e.g. \"512MiB\", \"1GiB\")")


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 86400:
        return f"{seconds // 86400}d {seconds % 86400 // 3600}h"
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    if seconds >= 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds}s"
