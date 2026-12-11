#!/usr/bin/env python3
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Release metadata used by CI and the release workflow. The version lives in .version.

  check --base X.Y.Z (--published | --latest-release X.Y.Z)
      .version must be a stable X.Y.Z with its own CHANGELOG.md section; a changed
      version must exceed the base, an unchanged one is fine once published, and an
      unpublished one must exceed the latest published release.
  candidate --base X.Y.Z --pr N --sha SHA
      print X.Y.Z-prN.gSHA7 when .version differs from the base, nothing otherwise.
  notes --output FILE
      write the CHANGELOG.md section of .version as release notes.
  server-json --output FILE
      write the MCP Registry entry (server.json) of .version: the PyPI package, run as
      `rouseabout mcp` over stdio. The registry checks that the package's description
      (README.md) names it in an `mcp-name:` line.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STABLE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
REPOSITORY_URL = "https://github.com/kogeler/rouseabout"
MCP_NAME = "io.github.kogeler/rouseabout"  # the namespace is proven by GitHub OIDC from this repository
MCP_SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
MCP_TITLE = "rouseabout"
# At most 100 characters (the schema's limit).
MCP_DESCRIPTION = "Start, list and stop the Remote Control servers of your Claude Code projects on a Linux machine"


class MetaError(ValueError):
    pass


def parse(value: str, source: str) -> tuple[int, int, int]:
    match = STABLE.fullmatch(value.strip())
    if match is None:
        raise MetaError(f"{source} is not a stable X.Y.Z version: {value!r}")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def current(root: Path = REPO) -> str:
    version = (root / ".version").read_text(encoding="utf-8").strip()
    parse(version, ".version")
    return version


def changelog_section(version: str, root: Path = REPO) -> str:
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = list(re.finditer(rf"^## {re.escape(version)}$", text, re.MULTILINE))
    if len(headings) != 1:
        raise MetaError(f"CHANGELOG.md must have exactly one '## {version}' section")
    start = headings[0].end()
    following = re.search(r"^## ", text[start:], re.MULTILINE)
    body = text[start:start + following.start() if following else len(text)].strip()
    if not re.search(r"^- ", body, re.MULTILINE):
        raise MetaError(f"CHANGELOG.md section {version} has no entries")
    return body


def check(base: str, published: bool, latest_release: str | None, root: Path = REPO) -> str:
    version = current(root)
    changelog_section(version, root)
    if parse(version, ".version") == parse(base, "base version"):
        if published:
            return f"ok .version {version} is unchanged and already published"
        if latest_release is None:
            raise MetaError("an unpublished version needs --latest-release")
        base = latest_release
    elif latest_release is not None and parse(latest_release, "latest release") > parse(base, "base version"):
        base = latest_release  # a raised version must also exceed what is already published
    if parse(version, ".version") <= parse(base, "comparison base"):
        raise MetaError(f".version must be raised: it is {version}, the comparison base is {base}")
    return f"ok .version raised: {base} -> {version}"


def candidate(base: str, pr: str, sha: str, root: Path = REPO) -> str:
    if not re.fullmatch(r"[1-9][0-9]*", pr) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise MetaError("candidate needs a pull request number and a full commit SHA")
    version = current(root)
    return "" if version == base.strip() else f"{version}-pr{pr}.g{sha[:7]}"


def notes(root: Path = REPO) -> str:
    version = current(root)
    return f"{changelog_section(version, root)}\n\nFull changelog: {REPOSITORY_URL}/blob/v{version}/CHANGELOG.md\n"


def server_json(root: Path = REPO) -> dict:
    version = current(root)
    name = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["name"]
    readme = (root / "README.md").read_text(encoding="utf-8")
    if not re.search(rf"^(<!-- )?mcp-name: {re.escape(MCP_NAME)}( -->)?$", readme, re.MULTILINE):
        raise MetaError(f"README.md must have a line 'mcp-name: {MCP_NAME}': the registry looks for it on PyPI")
    return {
        "$schema": MCP_SCHEMA,
        "name": MCP_NAME,
        "title": MCP_TITLE,
        "description": MCP_DESCRIPTION,
        "version": version,
        "websiteUrl": REPOSITORY_URL,
        "repository": {"url": REPOSITORY_URL, "source": "github"},
        "packages": [{
            "registryType": "pypi",
            "registryBaseUrl": "https://pypi.org",
            "identifier": name,
            "version": version,
            "runtimeHint": "uvx",
            "transport": {"type": "stdio"},
            # Nothing optional: a client that could not ask for its value would pass it bare.
            "packageArguments": [{"type": "positional", "value": "mcp"}],
        }],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p_check = commands.add_parser("check")
    p_check.add_argument("--base", required=True)
    state = p_check.add_mutually_exclusive_group(required=True)
    state.add_argument("--published", action="store_true")
    state.add_argument("--latest-release")
    p_candidate = commands.add_parser("candidate")
    p_candidate.add_argument("--base", required=True)
    p_candidate.add_argument("--pr", required=True)
    p_candidate.add_argument("--sha", required=True)
    p_notes = commands.add_parser("notes")
    p_notes.add_argument("--output", type=Path, required=True)
    p_server = commands.add_parser("server-json")
    p_server.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            print(check(args.base, args.published, args.latest_release))
        elif args.command == "candidate":
            print(candidate(args.base, args.pr, args.sha))
        elif args.command == "server-json":
            document = server_json()
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
            print(f"{MCP_NAME} {document['version']}")
        else:
            args.output.write_text(notes(), encoding="utf-8")
            print(current())
    except (OSError, KeyError, ValueError) as exc:  # MetaError, a broken pyproject.toml (TOMLDecodeError)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
