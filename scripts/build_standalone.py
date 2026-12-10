#!/usr/bin/env python3
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Build the one-file rouseabout executable for this Linux machine (amd64 or arm64).

Run with the Python that has requirements/standalone.txt installed; the result is
dist/rouseabout-linux-<arch>. ROUSEABOUT_BUILD_VERSION stamps a pull request
candidate (X.Y.Z-prN.gSHA, where X.Y.Z is .version) instead of .version itself.
"""

from __future__ import annotations

import os
import platform
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CANDIDATE_ENV = "ROUSEABOUT_BUILD_VERSION"
ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def artifact_name(system: str = sys.platform, machine: str = platform.machine()) -> str:
    arch = ARCHITECTURES.get(machine.lower())
    if system != "linux" or arch is None:
        raise SystemExit(f"unsupported standalone target: {system}/{machine}")
    return f"rouseabout-linux-{arch}"


def version_file(work: Path) -> Path:
    """The .version to bundle: the repository's, or a stamped pull request candidate."""
    candidate = os.environ.get(CANDIDATE_ENV, "")
    if not candidate:
        return REPO / ".version"
    release = (REPO / ".version").read_text(encoding="utf-8").strip()
    if not re.fullmatch(re.escape(release) + r"-pr[1-9][0-9]*\.g[0-9a-f]{7}", candidate):
        raise SystemExit(f"{CANDIDATE_ENV} must be {release}-prN.gSHA7, got {candidate!r}")
    stamped = work / "candidate" / ".version"
    stamped.parent.mkdir(parents=True, exist_ok=True)
    stamped.write_text(candidate + "\n", encoding="utf-8")
    return stamped


def main() -> int:
    import PyInstaller.__main__

    name = artifact_name()
    dist = REPO / "dist"
    work = REPO / "build" / "standalone"
    package = REPO / "src" / "rouseabout"
    PyInstaller.__main__.run([
        str(REPO / "scripts" / "standalone_entry.py"),
        "--name", name,
        "--onefile",
        "--console",
        "--clean",
        "--noconfirm",
        "--distpath", str(dist),
        "--workpath", str(work),
        "--specpath", str(work),
        "--paths", str(REPO / "src"),
        "--add-data", f"{version_file(work)}{os.pathsep}rouseabout",
        "--add-data", f"{package / 'config.example.toml'}{os.pathsep}rouseabout",
    ])
    artifact = dist / name
    if not artifact.is_file():
        raise SystemExit(f"PyInstaller did not create {artifact}")
    print(artifact)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
