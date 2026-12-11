# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""scripts/ci_tools.py: the pinned tools and the MCP Registry steps, without the network."""

import hashlib
import importlib.util
import io
import re
import subprocess
import sys
import tarfile
import urllib.error
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("ci_tools", REPO / "scripts" / "ci_tools.py")
ci_tools = importlib.util.module_from_spec(_spec)
sys.modules["ci_tools"] = ci_tools
_spec.loader.exec_module(ci_tools)


def test_pins():
    for name, tool in ci_tools.TOOLS.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", tool["version"]), name
        assert tool["url"].startswith("https://github.com/") and set(tool["sha256"]) <= set(tool["arch"]), name
        assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in tool["sha256"].values()), name


def test_the_workflows_use_them():
    """One place for the pins: no workflow downloads a tool by itself."""
    workflows = REPO / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.skip("no CI files here (the source distribution leaves them out)")
    text = "".join(path.read_text() for path in workflows.glob("*.yml"))
    assert "releases/download" not in text and "sha256sum -c -" not in text
    assert "scripts/ci_tools.py registry validate" in text and "scripts/ci_tools.py registry publish" in text


def archive(tmp_path, member="demo", data=b"#!/bin/sh\necho demo\n"):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo(member)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    path = tmp_path / "demo.tar.gz"
    path.write_bytes(buffer.getvalue())
    return path, hashlib.sha256(buffer.getvalue()).hexdigest()


def test_fetch(tmp_path, monkeypatch):
    path, digest = archive(tmp_path)
    monkeypatch.setitem(ci_tools.TOOLS, "demo", {"version": "1.0.0", "url": path.as_uri(), "arch": {"amd64": "x"},
                                                 "sha256": {"amd64": digest}})
    tool = ci_tools.fetch("demo", tmp_path / "cache", "amd64")
    assert tool == tmp_path / "cache" / "demo-1.0.0-amd64" / "demo" and subprocess.run([tool]).returncode == 0
    path.unlink()
    assert ci_tools.fetch("demo", tmp_path / "cache", "amd64") == tool  # once
    with pytest.raises(ci_tools.ToolError, match="pinned for amd64 only, not arm64"):
        ci_tools.fetch("demo", tmp_path / "cache", "arm64")
    with pytest.raises(ci_tools.ToolError, match="cannot download"):
        ci_tools.fetch("demo", tmp_path / "other", "amd64")
    archive(tmp_path)
    ci_tools.TOOLS["demo"]["sha256"]["amd64"] = "0" * 64
    with pytest.raises(ci_tools.ToolError, match="does not match its pinned SHA-256"):
        ci_tools.fetch("demo", tmp_path / "other", "amd64")
    path, digest = archive(tmp_path, member="else")
    ci_tools.TOOLS["demo"]["sha256"]["amd64"] = digest
    with pytest.raises(ci_tools.ToolError, match="holds no demo"):
        ci_tools.fetch("demo", tmp_path / "other", "amd64")


class Run:
    """Stands in for subprocess.run: the publisher's answers, in order."""

    def __init__(self, *codes):
        self.codes, self.calls = list(codes), []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv[3:])
        return subprocess.CompletedProcess(argv, self.codes.pop(0))


def test_registry(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    slept = []
    run = Run(1, 0)
    assert ci_tools.registry("validate", None, Path("/p"), run=run, sleep=slept.append) == 0
    assert slept == [20] and [c[0] for c in run.calls] == ["validate", "validate"]
    assert ci_tools.registry("validate", None, Path("/p"), run=Run(1, 1, 1), sleep=slept.append) == 1
    assert "::error::the MCP Registry did not validate server.json" in capsys.readouterr().out
    # Publish: listed already; then a failed login, a failed publish, and a success.
    assert ci_tools.registry("publish", "1.0.0", Path("/p"), run=Run(), is_listed=lambda v: True) == 0
    assert "::notice::io.github.kogeler/rouseabout 1.0.0 is in the MCP Registry" in capsys.readouterr().out
    run, slept = Run(1, 0, 1, 0, 0), []
    assert ci_tools.registry("publish", "1.0.0", Path("/p"), run=run, sleep=slept.append,
                             is_listed=lambda v: False) == 0
    assert [c[0] for c in run.calls] == ["login", "login", "publish", "login", "publish"] and slept == [60, 60]
    assert ci_tools.registry("publish", "1.0.0", Path("/p"), run=Run(*[1] * 6), sleep=slept.append,
                             is_listed=lambda v: False) == 1
    monkeypatch.delenv("GITHUB_ACTIONS")
    ci_tools.annotate("error", "plain")
    assert capsys.readouterr().out.endswith("error: plain\n")


def test_listed():
    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    assert ci_tools.listed("1.0.0", lambda url, timeout: Answer()) is True

    def missing(url, timeout):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    assert ci_tools.listed("1.0.0", missing) is False


def test_main(tmp_path, monkeypatch, capsys):
    path, digest = archive(tmp_path)
    monkeypatch.setitem(ci_tools.TOOLS, "demo", {"version": "1.0.0", "url": path.as_uri(),
                                                 "arch": {ci_tools.machine(): "x"},
                                                 "sha256": {ci_tools.machine(): digest}})
    monkeypatch.setattr(ci_tools, "TOOLS", {**ci_tools.TOOLS})
    assert ci_tools.main(["fetch", "demo", "--dir", str(tmp_path / "c")]) == 0
    assert capsys.readouterr().out.strip().endswith("/demo")
    with pytest.raises(SystemExit):
        ci_tools.main(["registry", "publish"])
    monkeypatch.setattr(ci_tools, "fetch", lambda *a: (_ for _ in ()).throw(ci_tools.ToolError("offline")))
    assert ci_tools.main(["registry", "validate"]) == 1 and "error: offline" in capsys.readouterr().err
    monkeypatch.setattr(ci_tools, "fetch", lambda *a: Path("/p"))
    monkeypatch.setattr(ci_tools, "registry", lambda action, version, publisher: 0)
    assert ci_tools.main(["registry", "publish", "--version", "1.0.0"]) == 0
