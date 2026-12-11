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


def test_pr_body(root):
    """The pull request's own text stays as it is; the changelog part goes at its end, or where it is."""
    block = f"{meta.PR_START}\n## 1.3.0\n\n- New.\n{meta.PR_END}\n"
    assert meta.pr_body("", "1.2.0", root) == block
    assert meta.pr_body("What and why.\r\n\r\nChecked.\n\n", "1.2.0", root) == (
        f"What and why.\n\nChecked.\n\n{block}")
    once = meta.pr_body("Text.", "1.2.0", root)
    assert meta.pr_body(once, "1.2.0", root) == once  # every push: nothing changes
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 1.3.0\n\n- New.\n- Newer.\n\n## 1.2.0\n\n- Old.\n")
    edited = once.replace("Text.", "Text, edited.") + "\nA note after it.\n"
    assert meta.pr_body(edited, "1.2.0", root) == (
        f"Text, edited.\n\n{meta.PR_START}\n## 1.3.0\n\n- New.\n- Newer.\n{meta.PR_END}\n\nA note after it.\n")
    assert meta.pr_body(once, "1.3.0", root) == (  # .version not raised: no release
        f"Text.\n\n{meta.PR_START}\nReleases nothing: `.version` stays 1.3.0.\n{meta.PR_END}\n")
    for broken in (meta.PR_START, meta.PR_END, once + once, f"{meta.PR_END} {meta.PR_START}"):
        with pytest.raises(meta.MetaError, match="markers of the pull request's body are broken"):
            meta.pr_body(broken, "1.2.0", root)
    with pytest.raises(meta.MetaError, match="exceed GitHub's 65536 characters"):
        meta.pr_body("x" * meta.PR_BODY_MAX, "1.2.0", root)
    (root / "CHANGELOG.md").write_text(f"## 1.3.0\n\n- New {meta.PR_END}.\n")
    with pytest.raises(meta.MetaError, match=r"section 1\.3\.0 holds a marker"):
        meta.pr_body("", "1.2.0", root)
    with pytest.raises(meta.MetaError, match="base version is not a stable"):
        meta.pr_body("", "main", root)


def test_the_pr_body_workflow():
    """It edits pull requests only, of this repository's branches only, and never runs their code with
    pull_request_target; it runs again when the body is edited, and does not overwrite an edit."""
    workflow = REPO / ".github" / "workflows" / "pr-body.yml"
    if not workflow.exists():
        pytest.skip("no CI files here (the source distribution leaves them out)")
    text = workflow.read_text()
    assert ("on:\n  pull_request:\n    branches: [main]\n    types: [opened, reopened, synchronize, edited]\n"
            in text and "secrets." not in text)
    assert "\n  pull_request_target:" not in text
    assert "permissions:\n  contents: read\n  pull-requests: write\n\n" in text
    assert "if: github.event.pull_request.head.repo.full_name == github.repository" in text
    assert text.count("persist-credentials: false") == text.count("uses: actions/checkout@") == 2
    assert "python -I scripts/release_meta.py pr-body" in text and "if (now !== read)" in text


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
    capsys.readouterr()
    body, updated = tmp_path / "body.md", tmp_path / "updated.md"
    body.write_text("Why.\n")
    assert meta.main(["pr-body", "--base", "0.0.1", "--body", str(body), "--output", str(updated)]) == 0
    assert capsys.readouterr().out == f"pull request body: ## {meta.current()}\n"
    written = updated.read_text()
    assert written.startswith(f"Why.\n\n{meta.PR_START}\n## {meta.current()}\n\n") and "\n- " in written
    assert meta.main(["pr-body", "--base", meta.current(), "--body", str(body), "--output", str(updated)]) == 0
    assert capsys.readouterr().out == f"pull request body: Releases nothing: `.version` stays {meta.current()}.\n"
