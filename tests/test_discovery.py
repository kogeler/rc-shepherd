# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
import os
from pathlib import Path

import pytest

from conftest import fake_lock, fake_proc
from rouseabout import procscan
from rouseabout.discovery import (
    HOME_REASON,
    DiscoveryError,
    discover,
    encode_project_path,
    last_activity,
    match_pattern,
)


def test_encode_project_path():
    assert encode_project_path("/home/u/projects/my-app") == "-home-u-projects-my-app"
    assert encode_project_path("/a/b.c_d") == "-a-b-c-d"


def untrusted(path):
    return f"untrusted: run `rouseabout trust {path}` in a terminal"


def states(candidates):
    return {c.name: (c.state, c.reason) for c in candidates}


def test_reasons(load, projects, home, tmp_path):
    projects.add("ok")
    raw = projects.add("untrusted", trust=False)
    projects.add("no-entry", trust=None)
    projects.add("fresh", transcripts=False)  # trusted, never used: can be started
    projects.add("app-archive")
    projects.add("denied-by-path")
    (home / "projects" / ".hidden").mkdir()
    projects.data[str(home / "projects" / "gone")] = {"hasTrustDialogAccepted": True}
    projects.data[str(tmp_path / "outside")] = {"hasTrustDialogAccepted": True}
    projects.write()
    cfg = load('[discovery]\ndeny = ["*-archive", "~/projects/denied-*"]\n')
    # Only Claude's list counts by default: "no-entry" is not in ~/.claude.json, "outside" is outside the home.
    assert states(discover(cfg, opened={home / "projects" / "ok"})) == {
        "ok": ("open", "started"),
        "untrusted": ("skip", untrusted(raw)),
        "fresh": ("available", "available: rouseabout open fresh"),
        "app-archive": ("skip", "deny: *-archive"),
        "denied-by-path": ("skip", "deny: ~/projects/denied-*"),
        "gone": ("skip", "missing directory"),
    }
    candidate = next(c for c in discover(cfg) if c.name == "ok")
    assert (candidate.serve, candidate.eligible, candidate.options) == (False, True, cfg.defaults)


def test_allow_list_and_depth_scan(load, projects, home):
    projects.add("api")
    web = projects.add("web", trust=None, transcripts=False)
    projects.add("misc")
    cfg = load('[discovery]\nallow = ["api", "web"]\nroots = ["~/projects"]\ndepth = 1\n')
    # A finite depth walks the root: "web" is listed although Claude does not know it, and so is the
    # root itself (min_depth = 0: it can be a project too).
    assert states(discover(cfg)) == {
        "api": ("available", "available: rouseabout open api"),
        "web": ("skip", untrusted(web)),
        "misc": ("skip", "not in allow list"),
        "projects": ("skip", "not in allow list"),
    }


def test_depth_and_multiple_roots(load, projects, home, tmp_path):
    projects.add("x", root=home / "projects" / "team")
    projects.add("y", root=tmp_path / "srv")
    cfg = load(f'[discovery]\nroots = ["~/projects", "{tmp_path / "srv"}"]\ndepth = 2\n')
    result = states(discover(cfg))
    assert result["x"][0] == "available" and result["y"][0] == "available"
    assert result["team"] == ("skip", untrusted(home / "projects" / "team"))
    assert "x" not in states(discover(load('[discovery]\ndepth = 1\n')))


def test_min_depth_and_project_marker(load, projects, home):
    root = home / "projects"
    api = projects.add("api", root=root / "work")
    projects.add("blog", root=root / "personal")
    projects.add("notes", root=root / "personal")
    (api / ".git").mkdir()
    (root / "personal" / "blog" / ".git").write_text("gitdir: elsewhere")  # a worktree's .git is a file
    for group in ("work", "personal"):  # trusted, with sessions: still never a candidate
        projects.add(group, root=root)
    cfg = load('[discovery]\nroots = ["~/projects"]\ndepth = 2\nmin_depth = 2\nproject_marker = ".git"\n')
    assert states(discover(cfg)) == {"api": ("available", "available: rouseabout open api"),
                                     "blog": ("available", "available: rouseabout open blog"),
                                     "notes": ("skip", "no .git entry")}
    cfg = load('[discovery]\nroots = ["~/projects"]\nmin_depth = 2\n')  # Claude's list, filtered the same way
    assert set(states(discover(cfg))) == {"api", "blog", "notes"}
    cfg = load('[discovery]\nroots = ["~/projects"]\ndepth = 2\n')  # the defaults keep every level
    assert {"work", "personal", "notes"} <= set(states(discover(cfg)))


def test_labels_and_the_hub_folder(load, projects, home, env):
    projects.add("api", root=home / "projects" / "work")
    projects.add("api", root=home / "projects" / "personal")
    cfg = load("")
    hub_dir = cfg.paths.hub_dir
    projects.data[str(hub_dir)] = {"hasTrustDialogAccepted": True}  # never a project
    projects.write()
    hub_dir.mkdir(parents=True)
    cfg = load('[discovery]\nroots = ["~"]\n')
    assert sorted(c.label for c in discover(cfg)) == ["personal/api", "work/api"]
    assert not any(c.path == hub_dir for c in discover(load(f'[discovery]\nroots = ["{hub_dir.parent}"]\n')))


def test_default_roots_cover_the_home_folder(load, projects, home):
    projects.add("x", root=home / "projects" / "team")
    projects.add("y", root=home / "code")
    worktree = projects.add("wt", root=home / "projects" / "team" / "x" / ".claude" / "worktrees")
    projects.add("cached", root=home / ".cache")
    projects.data[str(home)] = {"hasTrustDialogAccepted": True}
    projects.write()
    assert states(discover(load(""))) == {"x": ("available", "available: rouseabout open x"),
                                          "y": ("available", "available: rouseabout open y"),
                                          home.name: ("skip", HOME_REASON)}
    assert worktree.is_dir()


def test_unreadable_root_is_skipped(load, projects, home, monkeypatch):
    projects.add("a")
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == home / "projects":
            raise PermissionError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    assert states(discover(load('[discovery]\nroots = ["~/projects"]\ndepth = 1\nmin_depth = 1\n'))) == {
        "a": ("available", "available: rouseabout open a")}


def test_trust_helpers(load, projects, home):
    from rouseabout.discovery import in_scope, is_trusted
    a = projects.add("a")
    cfg = load('[discovery]\nroots = ["~/projects"]\ndepth = 1\n')
    assert is_trusted(cfg, a) and not is_trusted(cfg, home / "x")
    assert in_scope(cfg, a) and not in_scope(cfg, home / "projects" / "a" / "b")
    (home / ".claude.json").unlink()
    assert not is_trusted(cfg, a)


def test_last_activity_counts_subagents(load, projects, home):
    """While subagents work, the session's own transcript is silent: Claude Code writes theirs in
    <session>/subagents/."""
    path = projects.add("a", age=3600)
    cfg = load("")
    main = last_activity(cfg, path)
    folder = home / ".claude" / "projects" / encode_project_path(str(path))
    sub, other = folder / "s" / "subagents" / "agent-1.jsonl", folder / "s" / "tool-results" / "x.jsonl"
    for f in (sub, other):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}")  # `other`, written now, is no transcript
    os.utime(sub, (main - 60, main - 60))
    assert last_activity(cfg, path) == main
    os.utime(sub, (main + 600, main + 600))
    assert last_activity(cfg, path) == main + 600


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


def test_lock_holder(tmp_path):
    import fcntl
    lock = tmp_path / "supervisor.lock"
    assert procscan.lock_holder(lock) is None  # no file
    lock.write_text("")
    assert procscan.lock_holder(lock) is None  # nobody holds it
    fd = os.open(lock, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert procscan.lock_holder(lock) == os.getpid()  # the real /proc/locks
    finally:
        os.close(fd)
    assert procscan.lock_holder(lock) is None
    root = tmp_path / "proc"
    root.mkdir()
    fake_lock(root, lock, 4242)
    assert procscan.lock_holder(lock, root) == 4242
    other = tmp_path / "other.lock"
    other.write_text("")
    assert procscan.lock_holder(other, root) is None
    info = os.stat(lock)
    where = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    (root / "locks").write_text(f"1: FLOCK  ADVISORY  WRITE x {where} 0 EOF\n")
    assert procscan.lock_holder(lock, root) is None
    (root / "locks").write_text(f"1: -> FLOCK  ADVISORY  WRITE 7 {where} 0 EOF\n")  # a waiter
    assert procscan.lock_holder(lock, root) is None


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


def test_memory_of(tmp_path):
    proc = tmp_path / "proc"
    fake_proc(proc, 10, ["claude", "remote-control"], "/p", 1)
    (proc / "10" / "smaps_rollup").write_text("Rss: 300 kB\nPss: 200 kB\n")
    fake_proc(proc, 11, ["claude"], "/p", 10)
    (proc / "11" / "status").write_text("VmRSS: 100 kB\n")
    fake_proc(proc, 12, ["bash"], "/p", 11)  # nothing readable: not counted
    (proc / "12" / "smaps_rollup").write_text("Pss: lots\n")
    (proc / "12" / "status").write_text("Name: bash\n")
    fake_proc(proc, 15, ["loop"], "/p", 16)  # a pid reused while scanning can make a loop
    fake_proc(proc, 16, ["loop"], "/p", 15)
    (proc / "16" / "smaps_rollup").write_text("Pss: 1 kB\n")
    fake_proc(proc, 13, ["other"], "/p", 1)
    (proc / "13" / "smaps_rollup").write_text("Pss: 999 kB\n")
    (proc / "14").mkdir()  # gone while scanning
    (proc / "self").mkdir()
    assert procscan.memory_of(10, proc) == 300 * 1024
    assert procscan.memory_of(12, proc) is None
    assert procscan.memory_of(99, proc) is None
    assert procscan.memory_of(15, proc) == 1024
    # What a server started that left its tree (found by its mark) counts too, with its own children.
    fake_proc(proc, 20, ["npm", "run", "dev"], "/p", 1)
    (proc / "20" / "status").write_text("VmRSS: 50 kB\n")
    fake_proc(proc, 21, ["node"], "/p", 20)
    (proc / "21" / "status").write_text("VmRSS: 25 kB\n")
    assert procscan.memory_of(10, proc, also=[20, 11]) == (300 + 50 + 25) * 1024


def test_symbolic_links_follow_the_rules_of_their_target(load, projects, home, tmp_path):
    """The server runs in the folder a link leads to: a link cannot make an excluded folder a project."""
    root = home / "projects"
    secret = projects.add("secret", root=home / "private")
    (root / "alias").symlink_to(secret)
    projects.data[str(root / "alias")] = {"hasTrustDialogAccepted": True}  # trusted under the link's name
    (root / "loop").symlink_to(root)  # walked once, however deep the scan goes
    projects.write()
    cfg = load('[discovery]\nroots = ["~/projects", "~/private"]\ndepth = 3\nmin_depth = 1\n'
               'deny = ["~/private/*"]\n')
    result = states(discover(cfg))
    assert result["alias"] == ("skip", f"a symbolic link to {secret}: deny: ~/private/*")
    assert result["secret"] == ("skip", "deny: ~/private/*")
    cfg = load('[discovery]\nroots = ["~/projects"]\ndepth = 1\nmin_depth = 1\nallow = ["alias"]\n')
    assert states(discover(cfg))["alias"] == ("skip", "not in allow list")  # its target is not allowed
    # rouseabout's own folders, also through a link, and the runtime folder too.
    cfg.paths.state_file.parent.mkdir(parents=True)
    (root / "state").symlink_to(cfg.paths.state_file.parent)
    projects.data[str(cfg.paths.state_file.parent)] = {"hasTrustDialogAccepted": True}
    projects.write()
    cfg = load('[discovery]\nroots = ["~/projects", "/"]\ndepth = 0\n')
    found = {c.path for c in discover(cfg)}
    assert cfg.paths.state_file.parent not in found and root / "alias" in found  # trusted, below "/"
    assert states(discover(load('[discovery]\nroots = ["~/projects"]\ndepth = 1\nmin_depth = 1\n')))[
        "state"][1].endswith("rouseabout's own folder")


def test_claude_json_without_projects(load, home):
    (home / ".claude.json").write_text("{}")  # Claude Code trusts no folder yet
    assert discover(load("")) == []
    for broken, message in (("[]", "is not a JSON object"), ('{"projects": []}', "has a broken projects table")):
        (home / ".claude.json").write_text(broken)
        with pytest.raises(DiscoveryError, match=message):
            discover(load(""))
