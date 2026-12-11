# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_meta", REPO / "scripts" / "release_meta.py")
meta = importlib.util.module_from_spec(spec)
spec.loader.exec_module(meta)


@pytest.fixture
def root(tmp_path):
    (tmp_path / ".version").write_text("1.3.0\n")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## 1.3.0\n\n- New.\n\n## 1.2.0\n\n- Old.\n")
    return tmp_path


def test_repository_metadata_is_consistent():
    from rouseabout import __version__
    assert meta.current() == __version__
    assert "\n- " in "\n" + meta.changelog_section(__version__)


def test_check(root):
    assert meta.check("1.2.0", False, "1.2.0", root) == "ok .version raised: 1.2.0 -> 1.3.0"
    assert "already published" in meta.check("1.3.0", True, None, root)
    assert meta.check("1.3.0", False, "0.0.0", root) == "ok .version raised: 0.0.0 -> 1.3.0"
    with pytest.raises(meta.MetaError, match="must be raised"):
        meta.check("1.3.0", False, "1.3.0", root)  # unpublished, but not above the latest release
    with pytest.raises(meta.MetaError, match="must be raised"):
        meta.check("1.4.0", False, "1.2.0", root)
    with pytest.raises(meta.MetaError, match="needs --latest-release"):
        meta.check("1.3.0", False, None, root)
    # Raised above the base, but not above what is already published (a release made elsewhere).
    with pytest.raises(meta.MetaError, match=r"it is 1\.3\.0, the comparison base is 1\.10\.0"):
        meta.check("1.2.0", False, "1.10.0", root)
    assert meta.check("1.2.0", False, "1.1.0", root) == "ok .version raised: 1.2.0 -> 1.3.0"
    (root / ".version").write_text("1.3.0-rc1\n")
    with pytest.raises(meta.MetaError, match="not a stable"):
        meta.check("1.2.0", False, "1.2.0", root)


def test_changelog_section(root):
    assert meta.changelog_section("1.3.0", root) == "- New."
    with pytest.raises(meta.MetaError, match="exactly one"):
        meta.changelog_section("9.9.9", root)
    (root / "CHANGELOG.md").write_text("## 1.3.0\n\nNothing.\n")
    with pytest.raises(meta.MetaError, match="no entries"):
        meta.changelog_section("1.3.0", root)


def test_candidate(root):
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert meta.candidate("1.2.0", "7", sha, root) == "1.3.0-pr7.g0123456"
    assert meta.candidate("1.3.0", "7", sha, root) == ""
    with pytest.raises(meta.MetaError):
        meta.candidate("1.2.0", "x", sha, root)


def test_server_json(root):
    (root / "pyproject.toml").write_text('[project]\nname = "rouseabout"\n')
    (root / "README.md").write_text("# rouseabout\n\n<!-- mcp-name: io.github.kogeler/rouseabout -->\n")
    server = meta.server_json(root)
    assert len(server.pop("description")) <= 100  # the schema's limit
    assert server == {  # as the registry's validator accepted it: uvx rouseabout mcp, over stdio
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.kogeler/rouseabout",
        "title": "rouseabout",
        "version": "1.3.0",
        "websiteUrl": "https://github.com/kogeler/rouseabout",
        "repository": {"url": "https://github.com/kogeler/rouseabout", "source": "github"},
        "packages": [{"registryType": "pypi", "registryBaseUrl": "https://pypi.org", "identifier": "rouseabout",
                      "version": "1.3.0", "runtimeHint": "uvx", "transport": {"type": "stdio"},
                      "packageArguments": [{"type": "positional", "value": "mcp"}]}],
    }
    (root / "README.md").write_text("mcp-name: io.github.kogeler/rouseabout\n")  # visible works too
    assert meta.server_json(root)["name"] == "io.github.kogeler/rouseabout"
    # The registry looks for this very name in the package's description.
    for other in ("mcp-name: io.github.kogeler/other", "mcp-name: io.github.kogeler/rouseabout-next",
                  "the mcp-name: io.github.kogeler/rouseabout"):
        (root / "README.md").write_text(f"# rouseabout\n\n{other}\n")
        with pytest.raises(meta.MetaError, match="mcp-name"):
            meta.server_json(root)


def test_server_json_of_a_broken_project(root, monkeypatch, capsys):
    (root / "README.md").write_text("<!-- mcp-name: io.github.kogeler/rouseabout -->\n")
    for broken in ("[project]\n", "[project\n"):  # no name; not TOML
        (root / "pyproject.toml").write_text(broken)
        monkeypatch.setattr(meta, "server_json", lambda root=root: real(root))
        assert meta.main(["server-json", "--output", str(root / "server.json")]) == 1
        assert capsys.readouterr().err.startswith("error: ") and not (root / "server.json").exists()


real = meta.server_json


def test_main(tmp_path, capsys):
    out = tmp_path / "notes.md"
    assert meta.main(["notes", "--output", str(out)]) == 0
    assert "Full changelog: https://github.com/kogeler/rouseabout/blob/v" in out.read_text()
    assert meta.main(["check", "--base", "0.0.1", "--published"]) == 0
    assert meta.main(["candidate", "--base", "0.0.1", "--pr", "1", "--sha", "0" * 40]) == 0
    assert meta.main(["check", "--base", "999.0.0", "--published"]) == 1
    assert "must be raised" in capsys.readouterr().err
    server = tmp_path / "server.json"
    assert meta.main(["server-json", "--output", str(server)]) == 0
    assert json.loads(server.read_text())["version"] == meta.current()
    assert capsys.readouterr().out == f"io.github.kogeler/rouseabout {meta.current()}\n"
    nested = tmp_path / "new" / "folder" / "server.json"  # its folder is made
    assert meta.main(["server-json", "--output", str(nested)]) == 0 and nested.exists()
    (tmp_path / "file").write_text("")
    assert meta.main(["server-json", "--output", str(tmp_path / "file" / "server.json")]) == 1
