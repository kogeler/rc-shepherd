import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import Clock, Recorder, calls, fake_proc, wait_for
from rc_shepherd import supervisor as sv
from rc_shepherd.config import ServerOptions


@pytest.fixture
def make_sup(env, load, projects, fake_claude, tmp_path):
    script, _ = fake_claude
    projects.add("alpha")
    created = []

    def _make(extra: str = ""):
        cfg = load(f'[supervisor]\nclaude_bin = "{script}"\nstop_timeout = "1s"\n{extra}')
        rec = Recorder()
        proc_root = tmp_path / "proc"
        proc_root.mkdir(exist_ok=True)
        (proc_root / "meminfo").write_text("MemAvailable: 4194304 kB\n")
        s = sv.Supervisor(cfg, env={**os.environ, **env}, log=rec, clock=Clock(), wall=lambda: 5000.0,
                          proc_root=proc_root)
        s.rec = rec
        created.append(s)
        return s

    yield _make
    for s in created:
        s.stop_children(list(s.children.values()))
        for hook in s.hooks:
            hook.wait()


def alpha(s, home):
    return s.children[home / "projects" / "alpha"]


# -- pure helpers ----------------------------------------------------------------
def test_clean_line():
    assert sv.clean_line("\x1b[1A\x1b[J·\xa0Ready\r\n") == "· Ready"
    assert sv.clean_line("\x1b]8;;https://x\x1b\\link\x1b]8;;\x07 ok") == "link ok"


def test_build_command_options(monkeypatch):
    monkeypatch.setattr(sv.socket, "gethostname", lambda: "box")
    path = Path("/p/team/app")
    assert sv.build_command("claude", path, ServerOptions()) == [
        "claude", "remote-control", "--spawn", "same-dir", "--capacity", "32", "--name", "app"]
    opts = ServerOptions(permission_mode="acceptEdits", spawn="worktree", capacity=2, settings="/s.json",
                         chrome="on", name_template="{host}/{parent}/{name}", extra_args=("--verbose",))
    assert sv.build_command("c", path, opts) == [
        "c", "remote-control", "--spawn", "worktree", "--capacity", "2", "--name", "box/team/app",
        "--permission-mode", "acceptEdits", "--settings", "/s.json", "--chrome", "--verbose"]
    assert sv.build_command("c", path, ServerOptions(chrome="off"))[-1] == "--no-chrome"


def test_logger_text_and_json():
    out = io.StringIO()
    log = sv.Logger("text", out)
    log("hello")
    log("boom", "app", "error")
    jout = io.StringIO()
    sv.Logger("json", jout, wall=lambda: 12.3456)("hi", "app", "warning")
    assert out.getvalue() == "hello\nERROR: [app] boom\n"
    assert json.loads(jout.getvalue()) == {"ts": 12.346, "level": "warning", "project": "app", "msg": "hi"}
    assert sv.Logger().stream is sys.stdout


def test_pump_logs_each_recent_line_once(make_sup, monkeypatch):
    s = make_sup()
    monkeypatch.setattr(sv, "RECENT_LINES", 2)
    proc = type("P", (), {"stdout": iter(["a\n", "b\n", "\n", "a\n", "b\n", "c\n", "d\n", "a\n"])})()
    child = sv.Child(Path("/p/x"), ServerOptions())
    s._pump(child, proc)
    assert s.rec.messages("x") == ["a", "b", "c", "d", "a"]
    # A login error from a process that is no longer the child's current one is ignored.
    s._pump(child, type("P", (), {"stdout": iter(["You must be logged in\n"])})())
    assert child.login_failed is False


# -- lifecycle ---------------------------------------------------------------------
def test_step_starts_server_with_env_and_writes_state(make_sup, home, fake_claude):
    _, log = fake_claude
    s = make_sup('[defaults]\nenv = { EXTRA_VAR = "yes" }\n')
    s.step()
    child = alpha(s, home)
    assert child.status == "running" and child.running_options == child.options
    assert wait_for(lambda: calls(log))
    call = calls(log)[0]
    assert call["cwd"] == str(home / "projects" / "alpha") and call["extra"] == "yes"
    assert call["argv"][:3] == ["remote-control", "--spawn", "same-dir"]
    assert wait_for(lambda: "· Ready · demo" in s.rec.messages("alpha"))
    text = s.cfg.paths.state_file.read_text()
    entry = json.loads(text)["projects"][0]
    assert entry["pid"] == child.proc.pid and entry["since"] == 5000.0 and entry["restart_pending"] is False
    assert entry["options"]["env"] == {"EXTRA_VAR": "<hidden>"} and '"yes"' not in text  # the value reached claude only
    assert oct(s.cfg.paths.state_file.parent.stat().st_mode & 0o777) == "0o700"


def test_backoff_doubles_caps_and_resets(make_sup, home, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "exit")
    s = make_sup('restart_backoff = { base = "5s", max = "40s", healthy_after = "10m" }\n'.join(["", ""]))
    s.cfg.supervisor.backoff_max = 40.0
    s.step()
    child = alpha(s, home)
    child.proc.wait()
    s.reap()
    assert child.failures == 1 and child.next_start == 1005.0 and child.status == "retry in 5s"
    assert "exited with code 3" in child.last_error
    s.launch_due()
    assert child.proc is None
    for expected in (10, 20, 40, 40):
        s.clock.now = child.next_start
        s.launch_due()
        child.proc.wait()
        s.reap()
        assert child.next_start - s.clock.now == expected
    s.clock.now = child.next_start
    s.launch_due()
    child.proc.wait()
    s.clock.now += 600
    s.reap()
    assert child.failures == 1 and child.restarts == 6


def test_start_error_is_retried(make_sup, home):
    s = make_sup()
    s.cfg.supervisor.claude_bin = str(home / "missing")
    s.step()
    child = alpha(s, home)
    assert child.proc is None and child.failures == 1 and child.last_error.startswith("cannot start")


def test_memory_guard(make_sup, home, tmp_path):
    s = make_sup('min_free_memory = "8GiB"\n')
    s.step()
    s.step()
    child = alpha(s, home)
    assert child.proc is None and child.status == "waiting for memory"
    assert len([m for m in s.rec.messages("alpha") if m.startswith("waiting for memory")]) == 1
    (tmp_path / "proc" / "meminfo").write_text("MemAvailable: 9999999999 kB\n")
    s.step()
    assert child.proc is not None and child.memory_wait is False
    s.stop_children([child])
    (tmp_path / "proc" / "meminfo").unlink()
    s.step()
    assert child.proc is not None  # unknown memory never blocks


def test_on_failure_hook(make_sup, home, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "exit")
    marker = tmp_path / "hook.txt"
    script = "import sys; open(sys.argv[1], 'w').write(' '.join(sys.argv[2:]))"
    hook = f'{sys.executable} -c "{script}" {marker} {{name}} {{code}} {{failures}}'
    s = make_sup(f"on_failure = {json.dumps(hook)}\non_failure_after = 2\n")
    s.step()
    child = alpha(s, home)
    for _ in range(3):
        child.proc.wait()
        s.reap()
        s.clock.now = child.next_start
        s.launch_due()
    assert wait_for(marker.exists) and marker.read_text() == "alpha 3 2"
    assert sum("on_failure command started" in m for m in s.rec.messages("alpha")) == 1
    assert wait_for(lambda: s.reap() or not s.hooks)


@pytest.mark.parametrize("hook", ["'unclosed", "{missing}", "/nonexistent/hook"])
def test_on_failure_hook_errors(make_sup, home, hook):
    s = make_sup(f"on_failure = {json.dumps(hook)}\non_failure_after = 1\n")
    child = sv.Child(home / "x", ServerOptions())
    s._schedule_retry(child, 0, None)
    assert any("on_failure command failed" in m for m in s.rec.messages("x"))


def test_stop_children_kills_stubborn_process(make_sup, home, monkeypatch, fake_claude):
    monkeypatch.setenv("FAKE_MODE", "ignore")
    _, log = fake_claude
    s = make_sup()
    s.cfg.supervisor.stop_timeout = 0.3
    s.step()
    child = alpha(s, home)
    proc = child.proc
    assert wait_for(lambda: calls(log))
    s.stop_children([child, sv.Child(Path("/none"), ServerOptions())])
    assert proc.returncode == -signal.SIGKILL


def test_signal_on_dead_group_is_ignored():
    proc = subprocess.Popen(["true"], start_new_session=True)
    proc.wait()
    sv.Supervisor._signal(proc, signal.SIGTERM)


# -- discovery and reload -------------------------------------------------------------
def test_sync_adds_and_removes(make_sup, home):
    s = make_sup()
    s.step()
    proc = alpha(s, home).proc
    (home / ".claude.json").write_text(json.dumps({"projects": {}}))
    s.clock.now += s.cfg.discovery.interval
    s.step()
    assert s.children == {} and proc.poll() is not None
    assert "no longer served" in s.rec.messages("alpha")


def test_sync_keeps_children_when_claude_state_unreadable(make_sup, home):
    s = make_sup()
    s.step()
    (home / ".claude.json").write_text("{broken")
    s.clock.now += s.cfg.discovery.interval
    s.step()
    assert home / "projects" / "alpha" in s.children
    assert any(m.startswith("discovery skipped") for m in s.rec.messages())


def test_reload_keeps_old_config_when_invalid(make_sup, config_file):
    s = make_sup()
    s.step()
    config_file.write_text("[defaults]\nspawn = \"nope\"\n")
    s._on_reload()
    s.step()
    assert s.cfg.supervisor.stop_timeout == 1.0
    assert any("configuration not reloaded" in m for m in s.rec.messages())


def test_reload_defers_then_applies_changed_options(make_sup, home, config_file, fake_claude):
    script, log = fake_claude
    s = make_sup()
    s.step()
    child = alpha(s, home)
    first = child.proc
    config_file.write_text(f'[supervisor]\nclaude_bin = "{script}"\nstop_timeout = "1s"\n'
                           '[defaults]\nspawn = "worktree"\n')
    s._on_reload()
    s.step()
    assert child.proc is first and child.options.spawn == "worktree"
    state = json.loads(s.cfg.paths.state_file.read_text())
    assert state["projects"][0]["restart_pending"] is True
    sv.request(s.cfg.paths.state_file, {"action": "apply"})
    s.step()
    assert first.poll() is not None and child.proc is not first
    assert child.running_options.spawn == "worktree"
    assert "options changed, restarting" in s.rec.messages("alpha")
    assert wait_for(lambda: any("worktree" in c["argv"] for c in calls(log)))


def test_restart_requests(make_sup, home):
    s = make_sup()
    s.step()
    child = alpha(s, home)
    first = child.proc
    state_file = s.cfg.paths.state_file
    sv.request(state_file, {"action": "restart", "path": str(child.path)})
    sv.request(state_file, {"action": "restart", "path": "/unknown"})
    (sv.restart_dir(state_file) / "junk.json").write_text("not json")
    child.failures = 4
    s.step()
    assert first.poll() is not None and child.proc not in (None, first)
    assert child.restarts == 1 and child.failures == 0
    assert any("unknown project: /unknown" in m for m in s.rec.messages())
    assert any("unknown project: None" in m for m in s.rec.messages())
    assert list(sv.restart_dir(state_file).iterdir()) == []
    s.stop_children([child])
    child.next_start = s.clock.now + 100
    sv.request(state_file, {"action": "restart", "all": True})
    s.step()
    assert child.proc is not None and child.restarts == 1


def test_external_server_blocks_then_releases(make_sup, home, tmp_path):
    s = make_sup()
    path = home / "projects" / "alpha"
    fake_proc(tmp_path / "proc", 77, ["claude", "rc"], str(path), 1)
    s.step()
    s.step()
    child = alpha(s, home)
    assert child.proc is None and child.status == "served manually"
    assert sum("manual Remote Control" in m for m in s.rec.messages("alpha")) == 1
    assert json.loads(s.cfg.paths.state_file.read_text())["projects"][0]["pid"] == 77
    child.next_start = s.clock.now + 100
    for f in (tmp_path / "proc" / "77").iterdir():
        f.unlink()
    (tmp_path / "proc" / "77").rmdir()
    s.step()
    assert child.proc is not None and child.external_pid is None


def test_run_loop_signals_and_shutdown(make_sup):
    s = make_sup()
    ticks = []

    def sleep(_):
        ticks.append(1)
        if len(ticks) == 1:
            os.kill(os.getpid(), signal.SIGHUP)
            os.kill(os.getpid(), signal.SIGUSR1)
        else:
            os.kill(os.getpid(), signal.SIGTERM)

    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1)}
    try:
        s.run(tick=0, sleep=sleep)
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
    assert s.stopping and not s.cfg.paths.state_file.exists()
    assert any(m == "configuration reloaded" for m in s.rec.messages())
    assert s.rec.messages()[-1] == "supervisor stopped"


def test_state_is_never_written_through_a_foreign_folder(make_sup, tmp_path):
    s = make_sup()
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    trap = tmp_path / "trap"
    trap.mkdir()
    (trap / "state.tmp").symlink_to(victim)
    folder = s.cfg.paths.state_file.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(trap)
    with pytest.raises(sv.UnsafeStateDir):
        s.write_state()
    with pytest.raises(sv.UnsafeStateDir):
        sv.request(s.cfg.paths.state_file, {"action": "apply"})
    with pytest.raises(sv.UnsafeStateDir):
        s.run(tick=0, sleep=lambda _: None)
    assert victim.read_text() == "precious" and s.children == {}


def test_default_logger_and_environment(env, load):
    cfg = load("")
    s = sv.Supervisor(cfg)
    assert isinstance(s.log, sv.Logger) and s.env == dict(os.environ)


# -- login and Claude Code updates ---------------------------------------------------
def test_missing_login_waits_longest_and_notifies_at_once(make_sup, home, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "nologin")
    marker = tmp_path / "hook.txt"
    script = "import sys; open(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + chr(10))"
    hook = f'{sys.executable} -c "{script}" {marker} {{name}} {{reason}} {{failures}}'
    s = make_sup(f"on_failure = {json.dumps(hook)}\non_failure_after = 2\n")
    s.step()
    child = alpha(s, home)
    for _ in range(2):
        child.proc.wait()
        s.reap()
        assert child.last_error == sv.LOGIN_ERROR and child.status == "login required, retry in 5m 0s"
        assert child.next_start - s.clock.now == 300
        s.clock.now = child.next_start
        s.launch_due()
    assert wait_for(marker.exists) and wait_for(lambda: s.reap() or not s.hooks)
    assert marker.read_text() == "alpha login 1\n"
    assert ("error", "alpha", sv.LOGIN_ERROR) in s.rec.records


def switch_binary(link, target):
    tmp = link.with_name("next-link")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(link)


@pytest.fixture
def versions(fake_claude, tmp_path):
    script, _ = fake_claude
    newer = tmp_path / "bin" / "2.0"
    newer.write_text(script.read_text())
    newer.chmod(0o755)
    link = tmp_path / "bin" / "claude-link"
    link.symlink_to(script)
    return link, script, newer


def test_update_restarts_idle_servers_only(make_sup, home, tmp_path, versions):
    link, script, newer = versions
    s = make_sup()
    s.cfg.supervisor.claude_bin = str(link)
    s.step()
    child = alpha(s, home)
    first = child.proc
    assert child.binary == str(script)
    s.step()
    assert child.proc is first and child.outdated is False
    switch_binary(link, newer)
    proc = tmp_path / "proc"
    fake_proc(proc, 91, ["claude", "--print"], str(child.path), first.pid)  # the session kept in the folder
    fake_proc(proc, 92, ["bash", "-c", "make"], str(child.path), 91)  # ...running a command
    started = time.time()  # alpha's transcript was just written

    def check(seconds_later):
        s.wall = lambda: started + seconds_later
        s.clock.now += sv.IDLE_CHECK_EVERY
        s.step()

    check(3600)
    state = json.loads(s.cfg.paths.state_file.read_text())["projects"][0]
    assert child.proc is first and state["outdated"] is True and state["claude_version"] == "claude"
    assert sum("Claude Code updated (claude -> 2.0)" in m for m in s.rec.messages("alpha")) == 1
    remove_proc(proc, 92)
    check(60)  # no command, but the transcript changed a minute ago
    assert child.proc is first
    s.wall = lambda: started + 3600
    s.step()  # idle now, but checked at most every IDLE_CHECK_EVERY seconds
    assert child.proc is first
    check(3600)
    assert first.poll() is not None and child.proc not in (None, first)
    assert child.binary == str(newer) and child.outdated is False and child.restarts == 1
    assert "restarting on the new Claude Code version (its sessions are idle)" in s.rec.messages("alpha")


def remove_proc(root, pid):
    folder = root / str(pid)
    for f in folder.iterdir():
        f.unlink()
    folder.rmdir()


def test_sessions_idle_edge_cases(make_sup, home, tmp_path):
    s = make_sup()
    s.step()
    child = alpha(s, home)
    proc = tmp_path / "proc"
    assert s.sessions_idle(child)  # no session at all
    (proc / "93").mkdir()
    (proc / "93" / "stat").write_text(f"93 (claude) S {child.proc.pid} 0 0")  # cwd unreadable
    assert not s.sessions_idle(child)


def test_update_waits_for_manual_restart_when_off(make_sup, home, versions):
    link, _, newer = versions
    s = make_sup('restart_on_update = "off"\n')
    s.cfg.supervisor.claude_bin = str(link)
    s.step()
    child = alpha(s, home)
    first = child.proc
    switch_binary(link, newer)
    s.step()
    assert child.proc is first and child.outdated is True
    link.unlink()  # claude no longer found: nothing to compare
    s.step()
    assert child.proc is first
