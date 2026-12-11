# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""The Python package as PyPI shows and installs it (static checks: the CI job builds and installs it)."""

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
README = (REPO / "README.md").read_text(encoding="utf-8")
spec = importlib.util.spec_from_file_location("release_meta", REPO / "scripts" / "release_meta.py")
meta = importlib.util.module_from_spec(spec)
spec.loader.exec_module(meta)


RAW_URL = "https://raw.githubusercontent.com/kogeler/rouseabout/main/"


def repository_file(url: str) -> Path | None:
    """The file of this repository that an absolute URL shows, or None for another site or page."""
    for prefix in (f"{meta.REPOSITORY_URL}/blob/main/", RAW_URL):
        if url.startswith(prefix):
            return REPO / url.removeprefix(prefix).split("#")[0]
    return None


def anchors(markdown: Path) -> set[str]:
    """The anchors GitHub gives the headings of a page."""
    headings = re.findall(r"^#+ (.+)$", markdown.read_text(encoding="utf-8"), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


def test_readme_works_on_pypi():
    # PyPI shows README.md without the repository around it: a relative link or image would be broken there.
    targets = re.findall(r"\]\(([^)\s]+)\)", README) + re.findall(r"""(?:src|href)=["']([^"']+)""", README)
    assert targets
    assert [t for t in targets if not t.startswith("https://")] == []
    # A link into the repository leads to a file that is there, and to a heading it has.
    inside = [t for t in targets if repository_file(t) is not None]
    assert len(inside) >= 10 and RAW_URL + "doc/assets/demo.svg" in inside
    assert [t for t in inside if not repository_file(t).is_file()] == []
    assert [t for t in inside if "#" in t and t.split("#")[1] not in anchors(repository_file(t))] == []
    # The MCP Registry accepts the PyPI package only when its description names the server.
    assert f"<!-- mcp-name: {meta.MCP_NAME} -->" in README.splitlines()


def test_project_metadata():
    project = PYPROJECT["project"]
    assert project["name"] == "rouseabout" and project["readme"] == "README.md"
    assert project["dynamic"] == ["version"] and project["dependencies"] == []  # the standard library only
    assert project["requires-python"] == ">=3.11"
    assert project["scripts"] == {"rouseabout": "rouseabout.cli:main"}
    assert {"mcp", "mcp-server", "model-context-protocol"} <= set(project["keywords"])
    urls = project["urls"]
    assert set(urls) == {"Homepage", "Repository", "Documentation", "Issues", "Changelog", "Security"}
    assert all(url.startswith(meta.REPOSITORY_URL) for url in urls.values())
    files = [repository_file(url) for url in urls.values()]
    assert [f for f in files if f is not None and not f.is_file()] == [] and sum(f is not None for f in files) == 2
    assert "Operating System :: POSIX :: Linux" in project["classifiers"] and project["license"] == "MIT"


def test_build_configuration():
    # The build backend is the one CI installs by hash to build the packages.
    pinned = re.search(r"^hatchling==(\S+) ", (REPO / "requirements" / "build.txt").read_text(), re.MULTILINE)
    assert PYPROJECT["build-system"]["requires"] == [f"hatchling=={pinned.group(1)}"]
    targets = PYPROJECT["tool"]["hatch"]["build"]["targets"]
    assert targets["wheel"]["force-include"] == {".version": "rouseabout/.version"}
    # The source distribution builds the wheel by itself, and holds nothing else of the checkout (tmp/...).
    included = targets["sdist"]["only-include"]
    assert {"src", "pyproject.toml", ".version", "README.md", "LICENSE"} <= set(included)
    assert all((REPO / path).exists() for path in included)
    assert not {"tmp", ".github", "AGENTS.md", "CLAUDE.md", "TODO.md"} & set(included)


def test_the_workflows_pin_the_same_registry_publisher():
    """ci.yml validates the MCP Registry entry with the tool that release.yml publishes it with."""
    workflows = REPO / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.skip("no CI files here (the source distribution leaves them out)")
    pins = [dict(re.findall(r"MCP_PUBLISHER_(VERSION|SHA256): (\S+)", (workflows / name).read_text()))
            for name in ("ci.yml", "release.yml")]
    assert pins[0] == pins[1] and set(pins[0]) == {"VERSION", "SHA256"}
    assert re.fullmatch(r"[0-9a-f]{64}", pins[0]["SHA256"])
