#!/usr/bin/env python3
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""The tools CI downloads from GitHub releases, pinned in one place, and the MCP Registry steps.

    ci_tools.py fetch NAME [--dir DIR]
        download NAME (TOOLS below) for this machine once, check it against its pinned SHA-256,
        print its path (default folder: .cache/tools).
    ci_tools.py registry validate
        have the MCP Registry validate the entry of .version (scripts/release_meta.py
        server-json): three attempts, 20 s apart (a registry slow or down for a moment is no
        verdict).
    ci_tools.py registry publish --version X.Y.Z
        publish that entry (GitHub OIDC, in the release workflow), unless the registry lists the
        version already: six attempts, a minute apart, since PyPI may take minutes to show a new
        version to the registry; a fresh login each time (the registry's token lasts 5 minutes).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GITHUB = "https://github.com"
TOOLS = {
    "actionlint": {
        "version": "1.7.12",
        "url": GITHUB + "/rhysd/actionlint/releases/download/v{version}/actionlint_{version}_linux_{arch}.tar.gz",
        "arch": {"amd64": "amd64"},
        "sha256": {"amd64": "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"},
    },
    "gitleaks": {
        "version": "8.30.1",
        "url": GITHUB + "/gitleaks/gitleaks/releases/download/v{version}/gitleaks_{version}_linux_{arch}.tar.gz",
        "arch": {"amd64": "x64"},
        "sha256": {"amd64": "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"},
    },
    "mcp-publisher": {
        "version": "1.8.9",
        "url": GITHUB + "/modelcontextprotocol/registry/releases/download/v{version}/mcp-publisher_linux_{arch}.tar.gz",
        "arch": {"amd64": "amd64", "arm64": "arm64"},
        "sha256": {"amd64": "4d527ca8f1ced0394c962dc925c2a4a4addef441cbefd62501c875e9481823a8",
                   "arm64": "f4eb2e2f0a3d0693247efc117902ebcc651e1d1da973c85ed165db80a93e4fbb"},
    },
}
REGISTRY_ENTRY = "https://registry.modelcontextprotocol.io/v0/servers/io.github.kogeler%2Frouseabout/versions/{version}"


class ToolError(Exception):
    pass


def machine() -> str:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())


def fetch(name: str, folder: Path, arch: str | None = None) -> Path:
    """The tool's executable, downloaded once into `folder` and checked."""
    tool, arch = TOOLS[name], arch or machine()
    if arch not in tool["sha256"]:
        raise ToolError(f"{name} is pinned for {', '.join(sorted(tool['sha256']))} only, not {arch}")
    target = folder / f"{name}-{tool['version']}-{arch}" / name
    if target.exists():
        return target
    url = tool["url"].format(version=tool["version"], arch=tool["arch"][arch])
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            archive = response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ToolError(f"cannot download {url}: {getattr(exc, 'reason', exc)}") from None
    digest = hashlib.sha256(archive).hexdigest()
    if digest != tool["sha256"][arch]:
        raise ToolError(f"{url} does not match its pinned SHA-256 (got {digest})")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        try:
            data = tar.extractfile(name).read()
        except (KeyError, AttributeError):  # no such member, or not a file
            raise ToolError(f"{url} holds no {name}") from None
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    partial.write_bytes(data)
    partial.chmod(0o755)
    partial.replace(target)
    return target


def annotate(level: str, text: str) -> None:
    """A GitHub Actions annotation (plain text elsewhere)."""
    print(f"::{level}::{text}" if os.environ.get("GITHUB_ACTIONS") == "true" else f"{level}: {text}", flush=True)


def listed(version: str, opener=urllib.request.urlopen) -> bool:
    try:
        with opener(REGISTRY_ENTRY.format(version=version), timeout=30) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def attempts(count: int, pause: float, step, sleep=time.sleep) -> bool:
    """Run step() up to `count` times, `pause` seconds apart, until it returns True."""
    for attempt in range(1, count + 1):
        if step():
            return True
        if attempt < count:
            sleep(pause)
    return False


def server_json(folder: Path) -> Path:
    path = folder / "server.json"
    subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "release_meta.py"), "server-json", "--output",
                    str(path)], check=True)
    return path


def registry(action: str, version: str | None, publisher: Path, run=subprocess.run, sleep=time.sleep,
             is_listed=listed) -> int:
    with tempfile.TemporaryDirectory() as folder:
        entry = server_json(Path(folder))
        if action == "validate":
            if attempts(3, 20, lambda: run(["timeout", "60", str(publisher), "validate", str(entry)]).returncode == 0,
                        sleep):
                return 0
            annotate("error", "the MCP Registry did not validate server.json (see the lines above)")
            return 1

        def publish() -> bool:
            if is_listed(version):
                annotate("notice", f"io.github.kogeler/rouseabout {version} is in the MCP Registry")
                return True
            if run(["timeout", "120", str(publisher), "login", "github-oidc"]).returncode == 0 and \
                    run(["timeout", "120", str(publisher), "publish", str(entry)]).returncode == 0:
                annotate("notice", f"published io.github.kogeler/rouseabout {version} to the MCP Registry")
                return True
            return False

        if attempts(6, 60, publish, sleep):
            return 0
        annotate("error", "the MCP Registry did not take the entry: re-run this job (see the lines above)")
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p_fetch = commands.add_parser("fetch")
    p_fetch.add_argument("name", choices=sorted(TOOLS))
    p_fetch.add_argument("--dir", type=Path, default=REPO / ".cache" / "tools")
    p_registry = commands.add_parser("registry")
    p_registry.add_argument("action", choices=("validate", "publish"))
    p_registry.add_argument("--version")
    args = parser.parse_args(argv)
    if args.command == "registry" and args.action == "publish" and not args.version:
        parser.error("registry publish needs --version")
    try:
        if args.command == "fetch":
            print(fetch(args.name, args.dir))
            return 0
        publisher = fetch("mcp-publisher", REPO / ".cache" / "tools")
        return registry(args.action, args.version, publisher)
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
