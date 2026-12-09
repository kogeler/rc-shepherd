import os
from pathlib import Path

import pytest

from conftest import fake_proc
from rc_shepherd import procscan
from rc_shepherd.discovery import (
    HOME_REASON,
    DiscoveryError,
    discover,
    encode_project_path,
    last_activity,
    match_pattern,
)


def by_name(candidates):
    return {c.name: (c.serve, c.reason) for c in candidates}


def test_encode_project_path():
    assert encode_project_path("/home/u/projects/my-app") == "-home-u-projects-my-app"
    assert encode_project_path("/a/b.c_d") == "-a-b-c-d"


def test_auto_discovery_reasons(load, projects, home, tmp_path):
    projects.add("ok")
    projects.add("untrusted", trust=False)
    projects.add("no-entry", trust=None)
    projects.add("empty", transcripts=False)
    projects.add("old", age=40 * 86400)
    projects.add("app-archive")
    projects.add("denied-by-path")
    (home / "projects" / ".hidden").mkdir()
    (home / "projects" / "file.txt").write_text("x")
    projects.data[str(home / "projects" / "gone")] = {"hasTrustDialogAccepted": True}
    projects.data[str(home / "projects" / "a" / "deep")] = {"hasTrustDialogAccepted": True}
    projects.data[str(tmp_path / "outside")] = {"hasTrustDialogAccepted": True}
    projects.write()
    cfg = load('[discovery]\nactive_within = "30d"\ndeny = ["*-archive", "~/projects/denied-*"]\n')

    result = by_name(discover(cfg))

    # Only Claude's list counts by default: "no-entry" has no ~/.claude.json entry, "outside"
    # is outside the home, and "deep" is served at any depth.
    assert result == {
        "ok": (True, "has Claude sessions"),
        "untrusted": (False, "untrusted: run `claude` there once"),
        "deep": (False, "missing directory"),
        "empty": (False, "no Claude sessions"),
        "old": (False, "inactive for 40d 0h"),
        "app-archive": (False, "deny: *-archive"),
        "denied-by-path": (False, "deny: ~/projects/denied-*"),
        "gone": (False, "missing directory"),
    }


def test_allow_list_and_relaxed_requirements(load, projects, home):
    projects.add("api")
    projects.add("web", trust=None, transcripts=False)
    projects.add("misc")
    cfg = load('[discovery]\nallow = ["api", "web"]\nrequire_trust = false\nrequire_history = false\n'
               'roots = ["~/projects"]\ndepth = 1\n')  # a finite depth walks the root: finds "web"
    assert by_name(discover(cfg)) == {
        "api": (True, "has Claude sessions"),
        "web": (True, "found under root"),
        "misc": (False, "not in allow list"),
    }


def test_declared_projects_bypass_filters(load, projects, home, tmp_path):
    outside = projects.add("tool", root=tmp_path / "elsewhere", transcripts=False)
    projects.add("skipme")
    untrusted = projects.add("raw", root=tmp_path / "elsewhere", trust=False)
    cfg = load(f"""
[discovery]
deny = ["*"]
[[project]]
path = "{outside}"
spawn = "worktree"
[[project]]
path = "~/projects/skipme"
enabled = false
[[project]]
path = "{untrusted}"
""")
    candidates = {c.name: c for c in discover(cfg)}
    assert candidates["tool"].serve and candidates["tool"].reason == "declared in config"
    assert candidates["tool"].options.spawn == "worktree"
    assert candidates["skipme"].reason == "disabled in config"
    assert candidates["raw"].reason == "untrusted: run `claude` there once"


def test_list_mode_ignores_roots(load, projects):
    a = projects.add("a")
    projects.add("b")
    cfg = load(f'[discovery]\nmode = "list"\n[[project]]\npath = "{a}"\n')
    assert by_name(discover(cfg)) == {"a": (True, "declared in config")}


def test_depth_and_multiple_roots(load, projects, home, tmp_path):
    projects.add("x", root=home / "projects" / "team")
    projects.add("y", root=tmp_path / "srv")
    cfg = load(f'[discovery]\nroots = ["~/projects", "{tmp_path / "srv"}"]\ndepth = 2\n')
    result = by_name(discover(cfg))
    assert result["x"] == (True, "has Claude sessions") and result["y"][0]
    assert result["team"] == (False, "untrusted: run `claude` there once")
    cfg = load('[discovery]\ndepth = 1\n')
    assert "x" not in by_name(discover(cfg))


def test_default_serves_claude_projects_anywhere_in_home(load, projects, home, tmp_path):
    projects.add("x", root=home / "projects" / "team")
    projects.add("y", root=home / "code")
    projects.add("never-opened", trust=None, transcripts=False)
    worktree = projects.add("wt", root=home / "projects" / "team" / "x" / ".claude" / "worktrees")
    projects.add("cached", root=home / ".cache")
    projects.data[str(home)] = {"hasTrustDialogAccepted": True}  # trusted, but no session there yet
    projects.write()
    result = by_name(discover(load("")))
    assert result == {"x": (True, "has Claude sessions"), "y": (True, "has Claude sessions"),
                      home.name: (False, HOME_REASON)}
    assert worktree.is_dir()
    # A narrower root and a depth limit are optional filters.
    result = by_name(discover(load('[discovery]\nroots = ["~/projects"]\ndepth = 1\n')))
    assert "x" not in result and "y" not in result and result["never-opened"][0] is False


def test_a_root_is_served_like_a_project_but_never_the_home_folder(load, projects, home):
    projects.add("x")
    projects.data[str(home)] = {"hasTrustDialogAccepted": True}
    projects.write()
    transcripts = home / ".claude" / "projects" / encode_project_path(str(home))
    transcripts.mkdir(parents=True)
    (transcripts / "s.jsonl").write_text("{}")
    # Even trusted with sessions, the home folder cannot host Remote Control: Claude Code
    # never saves its trust. Declaring it does not help either.
    result = by_name(discover(load(f'[[project]]\npath = "{home}"\n')))
    assert result == {"x": (True, "has Claude sessions"), home.name: (False, HOME_REASON)}
    projects_root = home / "projects"
    projects.data[str(projects_root)] = {"hasTrustDialogAccepted": True}
    projects.write()
    hub = home / ".claude" / "projects" / encode_project_path(str(projects_root))
    hub.mkdir(parents=True)
    (hub / "s.jsonl").write_text("{}")
    assert by_name(discover(load('[discovery]\nroots = ["~/projects"]\n')))["projects"] == (
        True, "has Claude sessions")


def test_unreadable_root_is_skipped(load, projects, home, monkeypatch):
    projects.add("a")
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == home / "projects":
            raise PermissionError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    assert by_name(discover(load('[discovery]\nroots = ["~/projects"]\ndepth = 1\n'))) == {
        "a": (True, "has Claude sessions")}


def test_max_servers_keeps_most_recent(load, projects):
    projects.add("new", age=10)
    projects.add("mid", age=100)
    projects.add("older", age=1000)
    cfg = load('[discovery]\nmax_servers = 2\n')
    result = by_name(discover(cfg))
    assert result["new"][0] and result["mid"][0]
    assert result["older"] == (False, "max_servers (2) reached")


def test_last_activity_ignores_vanished_files(load, projects, monkeypatch):
    path = projects.add("a")
    cfg = load("")
    real_stat = Path.stat

    def stat(self, **kw):
        if self.suffix == ".jsonl":
            raise FileNotFoundError(self)
        return real_stat(self, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    assert last_activity(cfg, path) is None


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"projects": []}'])
def test_unreadable_claude_state(load, home, content):
    path = home / ".claude.json"
    if content is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(content)
    with pytest.raises(DiscoveryError):
        discover(load(""))


def test_match_pattern(home):
    path = home / "projects" / "web-app"
    assert match_pattern("web-*", path, home)
    assert match_pattern("~/projects/*", path, home)
    assert match_pattern(str(home) + "/projects/web-app", path, home)
    assert not match_pattern("api", path, home)
    assert not match_pattern("~", path, home)


# -- /proc ---------------------------------------------------------------------
@pytest.mark.parametrize("argv, expected", [
    ([], False),
    (["claude", "rc"], True),
    (["/home/u/.local/bin/claude", "remote-control", "--name", "x"], True),
    (["/home/u/.local/share/claude/versions/2.1", "--remote-control"], True),
    (["claude", "--remote-control=demo"], True),
    (["claude", "--rc"], True),
    (["claude", "--bg"], False),
    (["claude"], False),
    (["python", "rc"], False),
])
def test_is_rc_command(argv, expected):
    assert procscan.is_rc_command(argv) is expected


def test_find_external_servers(tmp_path):
    root = tmp_path / "proc"
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    fake_proc(root, 10, ["claude", "rc"], str(a), 1)
    fake_proc(root, 20, ["sh"], "/", 1)
    fake_proc(root, 21, ["claude", "remote-control"], str(b), 20)
    fake_proc(root, 22, ["claude", "rc"], str(b), 21)
    fake_proc(root, 30, ["claude", "rc"], str(tmp_path), 1)
    fake_proc(root, 40, ["claude", "rc"], str(c), 41)
    fake_proc(root, 50, ["claude", "rc"], str(c), 50)
    (root / "self").mkdir()
    (root / "99").mkdir()
    found = procscan.find_external_servers({a, b, c}, 20, root)
    assert found == {a: 10, c: 40}


def test_mem_available(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 100 kB\nMemAvailable:    2048 kB\n")
    assert procscan.mem_available(tmp_path) == 2048 * 1024
    (tmp_path / "meminfo").write_text("MemTotal: 100 kB\n")
    assert procscan.mem_available(tmp_path) is None
    (tmp_path / "meminfo").write_text("MemAvailable: lots\n")
    assert procscan.mem_available(tmp_path) is None
    os.unlink(tmp_path / "meminfo")
    assert procscan.mem_available(tmp_path) is None


def test_is_supervisor(tmp_path):
    root = tmp_path / "proc"
    fake_proc(root, 10, ["/venv/bin/python3", "-m", "rc_shepherd", "run"], "/", 1)
    fake_proc(root, 11, ["/home/u/.local/bin/rc-shepherd", "run"], "/", 1)
    fake_proc(root, 12, ["rc-shepherd", "status"], "/", 1)
    fake_proc(root, 13, ["bash"], "/", 1)  # a reused pid
    fake_proc(root, 14, ["/opt/rc-shepherd-linux-arm64", "run"], "/", 1)
    fake_proc(root, 15, ["/opt/not-rc-shepherd", "run"], "/", 1)
    assert [procscan.is_supervisor(p, root) for p in (10, 11, 12, 13, 14, 15, 99)] == [
        True, True, True, False, True, False, False]
    assert not any(procscan.is_supervisor(p, root) for p in (None, True, "10", 0, -1))


def test_children_of(tmp_path):
    root = tmp_path / "proc"
    fake_proc(root, 10, ["claude", "rc"], "/", 1)
    fake_proc(root, 11, ["claude", "--print"], "/", 10)
    fake_proc(root, 12, ["claude", "--print"], "/", 10)
    fake_proc(root, 13, ["other"], "/", 11)
    (root / "self").mkdir()
    (root / "99").mkdir()  # vanished process: no stat
    assert procscan.children_of(10, root) == [11, 12]
    assert procscan.children_of(13, root) == []


def test_cwd_of(tmp_path):
    root = tmp_path / "proc"
    fake_proc(root, 10, ["claude"], "/srv/app", 1)
    assert procscan.cwd_of(10, root) == "/srv/app"
    assert procscan.cwd_of(11, root) is None
