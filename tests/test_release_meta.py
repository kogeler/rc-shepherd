# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
import importlib.util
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


def test_main(tmp_path, capsys):
    out = tmp_path / "notes.md"
    assert meta.main(["notes", "--output", str(out)]) == 0
    assert "Full changelog: https://github.com/kogeler/rouseabout/blob/v" in out.read_text()
    assert meta.main(["check", "--base", "0.0.1", "--published"]) == 0
    assert meta.main(["candidate", "--base", "0.0.1", "--pr", "1", "--sha", "0" * 40]) == 0
    assert meta.main(["check", "--base", "999.0.0", "--published"]) == 1
    assert "must be raised" in capsys.readouterr().err
