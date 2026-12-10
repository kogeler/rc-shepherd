# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
import os
import subprocess
from pathlib import Path

import pytest

from conftest import FakeRun
from rouseabout import locate


def executable(path: Path, mode=0o755, text="#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def test_path_first_then_the_installers_places(tmp_path):
    home = tmp_path / "home"
    native = executable(home / ".local" / "bin" / "claude")
    local = executable(home / ".claude" / "local" / "claude")
    on_path = executable(tmp_path / "npm" / "bin" / "claude")
    path_env = f"relative:{tmp_path / 'empty'}::{tmp_path / 'npm' / 'bin'}"
    assert locate.find("claude", path_env, home) == str(on_path)
    assert locate.find("claude", str(tmp_path / "empty"), home) == str(native)  # the service PATH lacks it
    native.unlink()
    assert locate.find("claude", None, home) == str(local)


def test_absolute_and_home_relative_names(tmp_path):
    home = tmp_path / "home"
    mine = executable(home / "tools" / "claude-dev")
    assert locate.find(str(mine), "/usr/bin", home) == str(mine)
    assert locate.find("~/tools/claude-dev", "/usr/bin", home) == str(mine)
    with pytest.raises(locate.NotFound, match=f"not found in {home / 'tools'}"):
        locate.find("~/tools/claude", "/usr/bin", home)
    # What a relative path names depends on the folder it is run from: refused.
    with pytest.raises(locate.NotFound, match="tools/claude-dev: a relative path"):
        locate.find("tools/claude-dev", "/usr/bin", home)


def test_unusable_files_are_refused_and_reported(tmp_path):
    home = tmp_path / "home"
    shared = executable(tmp_path / "shared" / "claude", mode=0o775)  # group-writable
    executable(tmp_path / "plain" / "claude", mode=0o644)  # not executable
    (tmp_path / "dir" / "claude").mkdir(parents=True)
    link = tmp_path / "link" / "claude"
    link.parent.mkdir()
    link.symlink_to(shared)  # the file behind a link counts
    path_env = ":".join(str(tmp_path / d) for d in ("shared", "plain", "dir", "link", "shared"))
    with pytest.raises(locate.NotFound) as caught:
        locate.find("claude", path_env, home)
    message = str(caught.value)
    assert message.startswith(f"Claude Code (claude) not found in {tmp_path / 'shared'}, {tmp_path / 'plain'}, ")
    assert message.count(f"{tmp_path / 'shared'}, ") == 1  # each folder once
    assert f"{shared}: {shared} is writable by other users" in message
    assert f"{tmp_path / 'plain' / 'claude'}: not an executable file" in message
    assert f"{link}: {shared} is writable by other users" in message
    assert message.endswith("set supervisor.claude_bin to its absolute path, or run `rouseabout service install` "
                            "from a shell where `claude` works (the service keeps that shell's PATH)")
    assert caught.value.searched[-1] == str(home / ".claude" / "local")


def test_files_of_other_users_are_refused(tmp_path, monkeypatch):
    claude = executable(tmp_path / "bin" / "claude")
    me = os.getuid()
    if me == 0:
        pytest.skip("root owns everything it creates")
    monkeypatch.setattr(locate.os, "getuid", lambda: me + 1)  # as if it belonged to someone else
    with pytest.raises(locate.NotFound, match="belongs to another user"):
        locate.find(str(claude), None, tmp_path)


def test_version():
    run = FakeRun({("/c", "--version"): (0, "2.1.341 (Claude Code)\n")})
    assert locate.version("/c", {}, run) == "2.1.341"
    assert locate.version("/c", {}, FakeRun({("/c",): (1, "2.1.341")})) == ""
    assert locate.version("/c", {}, FakeRun({("/c",): (0, "")})) == ""
    assert locate.version("/c", {}, FakeRun({("/c",): subprocess.TimeoutExpired("c", 1)})) == ""
    assert locate.version("/nonexistent/claude", {}) == ""


def test_locator_reads_the_version_again_only_after_an_update(tmp_path):
    home = tmp_path / "home"
    claude = executable(home / ".local" / "bin" / "claude", text="#!/bin/sh\necho '2.1.332 (Claude Code)'\n")
    runs = []

    def run(argv, **kwargs):
        runs.append(argv)
        return subprocess.run(argv, **kwargs)

    locator = locate.Locator(run)
    env = {"PATH": "/usr/bin:/bin"}
    first = locator("claude", env, home)
    assert (first.path, first.version, first.describe()) == (str(claude), "2.1.332", f"{claude} (2.1.332)")
    assert locator("claude", env, home) is first and len(runs) == 1
    # Updated in place, as the native installer does: same path, new file.
    replacement = claude.with_name("claude.new")
    executable(replacement, text="#!/bin/sh\necho '2.1.341 (Claude Code)'\n")
    replacement.replace(claude)
    second = locator("claude", env, home)
    assert second.version == "2.1.341" and second.identity != first.identity and len(runs) == 2
    assert locate.Claude("/x", (), "").describe() == "/x (unknown version)"


def test_locator_when_the_file_goes_away_while_looked_at(tmp_path, monkeypatch):
    claude = executable(tmp_path / "bin" / "claude")

    def gone(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(locate, "identity", gone)
    with pytest.raises(locate.NotFound, match=f"{claude}: "):
        locate.Locator()(str(claude), {}, tmp_path)
