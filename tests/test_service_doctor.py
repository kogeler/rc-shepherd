import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeRun, fake_proc
from rc_shepherd import doctor, service
from rc_shepherd.config import load_config

LINGER = ("loginctl", "show-user")
PY = ["/py", "-P", "-m", "rc_shepherd"]


# -- service --------------------------------------------------------------------
def test_render_unit_quotes_and_config():
    python = service.own_command('/opt/py "3"/python', frozen=False)
    unit = service.render_unit(python, "/a b:/usr/bin", Path("/c/k.toml"))
    assert 'Environment="PATH=/a b:/usr/bin"' in unit
    assert 'ExecStart="/opt/py \\"3\\"/python" "-P" "-m" "rc_shepherd" "--config" "/c/k.toml" "run"' in unit
    assert "RestartPreventExitStatus=78" in unit and "KillMode=mixed" in unit
    assert '"--config"' not in service.render_unit(PY, "/bin")
    # systemd would expand %h and $HOME: both must reach the program as written.
    unit = service.render_unit(PY, "/odd%h$HOME", Path("/c/100%/$HOME.toml"))
    assert 'Environment="PATH=/odd%%h$HOME"' in unit
    assert '"--config" "/c/100%%/$$HOME.toml"' in unit


def test_standalone_executable_unit():
    assert service.own_command("/opt/rc-shepherd", frozen=True) == ["/opt/rc-shepherd"]
    unit = service.render_unit(service.own_command("/opt/rc-shepherd", frozen=True), "/bin", Path("/c.toml"))
    assert 'ExecStart="/opt/rc-shepherd" "--config" "/c.toml" "run"' in unit


@pytest.fixture
def outside(tmp_path):
    cgroup = tmp_path / "cgroup"
    cgroup.write_text("0::/user.slice/user-1000.slice/session-3.scope\n")
    return cgroup


@pytest.fixture
def inside(tmp_path):
    cgroup = tmp_path / "cgroup-in"
    cgroup.write_text(f"0::/user.slice/user@1000.service/app.slice/{service.UNIT_NAME}\n")
    return cgroup


def test_inside_unit(outside, inside, tmp_path):
    assert service.inside_unit(inside) and not service.inside_unit(outside)
    assert not service.inside_unit(tmp_path / "missing")


def test_install_writes_unit_and_starts(env, outside):
    run = FakeRun({LINGER: (0, "yes\n")})
    out = io.StringIO()
    assert service.install(env, out, run=run, cgroup_file=outside) == 0
    unit = service.unit_path(env).read_text()
    assert 'Environment="PATH=/usr/bin:/bin"' in unit
    assert f'ExecStart="{sys.executable}" "-P" "-m" "rc_shepherd" "run"' in unit
    assert run.calls[-1] == ["systemctl", "--user", "restart", service.UNIT_NAME]
    assert "warning" not in out.getvalue() and "installed and started" in out.getvalue()


def test_install_from_inside_the_unit_reports_before_restarting(env, inside):
    run = FakeRun({LINGER: (0, "no\n")})
    out = io.StringIO()
    assert service.install(env, out, run=run, command=PY, cgroup_file=inside) == 0
    assert run.calls[-1] == ["systemctl", "--user", "--no-block", "restart", service.UNIT_NAME]
    text = out.getvalue()
    assert text.index("lingering is off") < text.index("will disconnect, then reattach")


def test_install_without_start_warns_about_linger(env, inside):
    run = FakeRun({LINGER: (0, "no\n")})
    out = io.StringIO()
    assert service.install(env, out, run=run, command=PY, path_env="/x", start=False, cgroup_file=inside) == 0
    assert not any("restart" in c for c in run.calls)
    assert "lingering is off" in out.getvalue() and 'PATH=/x"' in service.unit_path(env).read_text()
    assert out.getvalue().endswith("service installed\n")


@pytest.mark.parametrize("failing", ["daemon-reload", "enable", "restart"])
def test_install_reports_systemctl_failures(env, failing, outside):
    run = FakeRun({("systemctl", "--user", failing): (1, ""), LINGER: (0, "yes")})
    out = io.StringIO()
    assert service.install(env, out, run=run, command=PY, cgroup_file=outside) == 1
    assert f"{failing} failed" in out.getvalue()


def test_uninstall(env, outside, inside):
    service.install(env, io.StringIO(), run=FakeRun({LINGER: (0, "yes")}), command=PY, cgroup_file=outside)
    run = FakeRun()
    out = io.StringIO()
    assert service.uninstall(env, out, run=run, cgroup_file=outside) == 0
    assert run.calls[0] == ["systemctl", "--user", "disable", "--now", service.UNIT_NAME]
    assert not service.unit_path(env).exists() and "removed" in out.getvalue()
    run = FakeRun()
    out = io.StringIO()
    assert service.uninstall(env, out, run=run, cgroup_file=inside) == 0
    assert "removed" not in out.getvalue() and "will end" in out.getvalue()
    assert run.calls[0] == ["systemctl", "--user", "disable", service.UNIT_NAME]
    assert run.calls[-1] == ["systemctl", "--user", "--no-block", "stop", service.UNIT_NAME]


def test_passthrough():
    run = FakeRun()
    service.passthrough("status", False, run=run)
    service.passthrough("logs", True, run=run)
    service.passthrough("logs", False, run=run, everything=True)
    assert run.calls[0][:4] == ["systemctl", "--user", "--no-pager", "status"]
    # Only rc-shepherd's own lines by default, not what the sessions' programs log (sudo...).
    assert run.calls[1][-5:] == ["-t", "rc-shepherd", "-t", "python3", "-f"]
    assert run.calls[2][-1] == "200"
    assert "SyslogIdentifier=rc-shepherd" in service.render_unit(PY, "/bin")


def test_unit_path_respects_xdg():
    assert service.unit_path({"HOME": "/h"}) == Path("/h/.config/systemd/user/rc-shepherd.service")


def test_unit_path_env_reads_back_what_render_unit_wrote():
    odd = '/a "q"\\b/100%h/$HOME:/usr/bin'
    assert service.unit_path_env(service.render_unit(PY, odd)) == odd
    assert service.unit_path_env("[Service]\nEnvironment=PYTHONUNBUFFERED=1\n") is None


def test_own_group(monkeypatch):
    user = SimpleNamespace(pw_name="me", pw_gid=500)
    groups = {500: SimpleNamespace(gr_name="me", gr_gid=500, gr_mem=[])}
    monkeypatch.setattr(service.pwd, "getpwuid", lambda uid: user)
    monkeypatch.setattr(service.grp, "getgrgid", lambda gid: groups[gid])
    assert service.own_group(1000) == 500
    groups[500].gr_mem = ["me", "other"]  # shared with someone else
    assert service.own_group(1000) is None
    groups[500] = SimpleNamespace(gr_name="users", gr_gid=500, gr_mem=[])  # a common group
    assert service.own_group(1000) is None
    user.pw_gid = 404  # a group missing from the group database
    assert service.own_group(1000) is None


def test_path_problems(tmp_path):
    uid, gid = os.getuid(), os.getgid()
    safe = tmp_path / "safe"
    safe.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    team = tmp_path / "team"
    team.mkdir()
    team.chmod(0o775)
    sticky = tmp_path / "sticky"
    (sticky / "mine").mkdir(parents=True)
    sticky.chmod(0o1777)
    link = tmp_path / "link"
    link.symlink_to(shared)
    (tmp_path / "safe-link").symlink_to(safe)
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    ok = [safe, safe / "missing" / "bin", sticky / "mine", tmp_path / "safe-link", tmp_path / "loop",
          "/usr/bin", "/bin"]
    assert service.path_problems(":".join(map(str, ok)), uid, gid) == []
    assert service.path_problems(f"{team}:{safe}", uid, gid) == []  # writable by the user's own group only
    assert service.path_problems(f"{team}", uid, -1) == [f"{team} is writable by other users"]
    bad = f"/usr/bin::.:bin:~/bin:{shared}:{link}:{sticky}:{sticky}/new/bin:/bin:."
    assert service.path_problems(bad, uid, gid) == [
        "an empty entry looks programs up in the current folder",
        ". is relative: programs are looked up from the current folder",
        "bin is relative: programs are looked up from the current folder",
        "~/bin is relative: programs are looked up from the current folder",  # systemd does not expand ~
        f"{shared} is writable by other users",
        f"{link}: {shared} is writable by other users",
        f"{sticky} is writable by other users",  # anyone may create files in /tmp: sticky or not
        f"{sticky}/new/bin: {sticky} is writable by other users",
    ]
    if uid != 0:  # root owns nothing that "belongs to another user"
        assert service.path_problems(str(safe), uid + 1, gid) == [f"{safe} belongs to another user (uid {uid})"]
    assert service.path_problems("/usr/bin") == []  # the user's own uid and group by default


def test_install_warns_about_an_unsafe_path(env, inside, tmp_path):
    out = io.StringIO()
    run = FakeRun({LINGER: (0, "yes")})
    assert service.install(env, out, run=run, command=PY, path_env="/usr/bin:.", start=False, cgroup_file=inside) == 0
    assert "warning: PATH: . is relative: programs are looked up from the current folder; " \
           "set a safe one with --path" in out.getvalue()


# -- doctor ---------------------------------------------------------------------
def healthy_run(overrides=None):
    answers = {
        ("/bin/claude", "--version"): (0, "2.1.0 (Claude Code)\n"),
        ("/bin/claude", "auth", "status"): (0, json.dumps({"loggedIn": True})),
        LINGER: (0, "yes\n"),
        ("systemctl", "--user", "is-active"): (0, "active\n"),
    }
    answers.update(overrides or {})
    return FakeRun(answers)


def levels(results):
    return {m: lvl for lvl, m in results}


def test_doctor_healthy(load, env, projects, tmp_path):
    projects.add("app")
    cfg = load("")
    (tmp_path / "meminfo").write_text("MemAvailable: 99999999 kB\n")
    service.unit_path(env).parent.mkdir(parents=True)
    service.unit_path(env).write_text(service.render_unit(PY, "/bin"))
    results = doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path)
    assert all(lvl == "ok" for lvl, _ in results)
    # The standalone executable is no Python: its unit has no -P and needs none.
    service.unit_path(env).write_text(service.render_unit(["/opt/rc-shepherd"], "/bin"))
    frozen = doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path)
    assert all(lvl == "ok" for lvl, _ in frozen)
    out = io.StringIO()
    assert doctor.report(results, out) == 0
    assert "✓ logged in to Claude" in out.getvalue() and "1 project(s) to serve" in out.getvalue()


def test_doctor_problems(load, env, projects, home, tmp_path):
    app = projects.add("app")
    projects.add("ghost", trust=False)
    inside = app / "rc-settings.json"
    inside.write_text("{}")
    inside.chmod(0o666)
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemAvailable: 1 kB\n")
    fake_proc(proc, 42, ["claude", "rc"], str(app), 1)
    service.unit_path(env).parent.mkdir(parents=True)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    unit = service.render_unit(PY, f"/bin:{shared}").replace('"-P" ', "")  # an older unit, with an unsafe PATH
    service.unit_path(env).write_text(unit)
    cfg = load(f"""
[[project]]
path = "~/projects/app"
permission_mode = "bypassPermissions"
allow_bypass = true
settings = "{inside}"
extra_args = ["--verbose", "--name with space"]
env = {{ TOKEN = "s3cret", PATH = "/usr/bin:{shared}" }}
[[project]]
path = "~/projects/ghost"
[[project]]
path = "~/projects/off"
enabled = false
[supervisor]
claude_bin = "/opt/claude"
on_failure = "notify {{name}}"
""")
    run = healthy_run({
        ("/bin/claude", "auth", "status"): (1, "not json"),
        LINGER: (1, ""),
        ("systemctl", "--user", "is-active"): (3, ""),
    })
    results = levels(doctor.checks(cfg, env, run=run, which=lambda b: "/bin/claude", proc_root=proc))
    assert results["not logged in: run `claude` then /login"] == "error"
    assert results["service not active (unknown): rc-shepherd service install"] == "warning"
    assert any(m.startswith("lingering is off") for m in results)
    assert results[f"declared project skipped: {home / 'projects' / 'ghost'} "
                   "(untrusted: run `claude` there once)"] == "warning"
    assert not any("off" in m and "declared" in m for m in results)
    assert results["app: bypassPermissions is enabled (allow_bypass = true)"] == "warning"
    assert results[f"app: settings file {inside} applies to every session (hooks, permissions)"] == "warning"
    assert results[f"app: settings file is inside {app}, sessions can edit it"] == "warning"
    assert results["app: extra_args passed to claude: --verbose '--name with space'"] == "warning"
    assert results["app: env sets PATH, TOKEN for the server and its sessions"] == "warning"
    assert results[f"app: env PATH: {shared} is writable by other users"] == "warning"
    assert not any("s3cret" in m for m in results)
    assert results["claude_bin is /opt/claude: make sure it is Claude Code"] == "warning"
    assert results["on_failure runs a command, outside Claude's permission checks: notify {name}"] == "warning"
    assert results[f"app: settings file is writable by other users: {inside}"] == "warning"
    assert results["app: served by a Remote Control outside the service (pid 42)"] == "ok"
    assert results["the service unit lets Python import modules from your home folder: "
                   "rewrite it with rc-shepherd service install"] == "warning"
    assert results[f"service PATH: {shared} is writable by other users: "
                   "rc-shepherd service install --path to fix"] == "warning"
    assert any(m.startswith("memory:") and lvl == "warning" for m, lvl in results.items())
    assert doctor.report(list((lvl, m) for m, lvl in results.items()), io.StringIO()) == 1


def test_doctor_missing_settings_binary_and_state(load, env, projects, tmp_path):
    projects.add("app")
    cfg = load('[defaults]\nsettings = "/nope/settings.json"\n')
    (tmp_path / "meminfo").write_text("")
    results = levels(doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path))
    assert results["app: settings file not found: /nope/settings.json"] == "error"
    assert not any(m.startswith("memory") for m in results)

    results = levels(doctor.checks(cfg, env, run=FakeRun(), which=lambda b: None, proc_root=tmp_path))
    assert results["claude binary not found: claude"] == "error"

    (cfg.paths.claude_json).write_text("broken")
    results = levels(doctor.checks(cfg, env, run=FakeRun(), which=lambda b: None, proc_root=tmp_path))
    assert any(m.startswith("cannot read") for m in results)


def test_doctor_no_project_and_command_errors(env, projects, tmp_path):
    cfg = load_config(None, env)
    run = FakeRun({
        ("/bin/claude", "--version"): OSError("boom"),
        ("/bin/claude", "auth", "status"): subprocess.TimeoutExpired("claude", 20),
    })
    (tmp_path / "meminfo").write_text("MemAvailable: 99999999 kB\n")
    results = levels(doctor.checks(cfg, env, run=run, which=lambda b: "/bin/claude", proc_root=tmp_path))
    assert results["claude: /bin/claude (unknown version)"] == "ok"
    assert results["0 project(s) to serve"] == "warning"
    assert results[f"configuration: {cfg.paths.config_file} (not found, using defaults)"] == "ok"


def test_doctor_ignores_servers_of_the_supervisor(load, env, projects, tmp_path):
    app = projects.add("app")
    cfg = load("")
    proc = tmp_path / "proc"
    fake_proc(proc, 500, ["python", "-m", "rc_shepherd", "run"], "/", 1)
    fake_proc(proc, 501, ["claude", "remote-control"], str(app), 500)
    cfg.paths.state_file.parent.mkdir(parents=True)
    cfg.paths.state_file.write_text('{"pid": 500}')
    results = doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=proc)
    assert not any("outside the service" in m for _, m in results)
    cfg.paths.state_file.write_text('{"pid": null}')
    results = doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=proc)
    assert any("outside the service (pid 501)" in m for _, m in results)


def test_doctor_safe_settings_file(load, env, projects, tmp_path):
    projects.add("app")
    projects.add("api")
    settings = tmp_path / "rc-settings.json"
    settings.write_text("{}")
    settings.chmod(0o600)
    cfg = load(f'[defaults]\nsettings = "{settings}"\n')
    (tmp_path / "meminfo").write_text("MemAvailable: 99999999 kB\n")
    results = doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path)
    # Only the reminder that the file applies, once per project: no other settings warning.
    assert [m for _, m in results if "settings file" in m] == [
        f"{name}: settings file {settings} applies to every session (hooks, permissions)" for name in ("api", "app")]


def test_purge_removes_existing_folders(tmp_path):
    present, missing = tmp_path / "cfg", tmp_path / "gone"
    (present / "sub").mkdir(parents=True)
    out = io.StringIO()
    service.purge([present, missing], out)
    assert not present.exists() and out.getvalue() == f"removed {present}\n"


def test_doctor_reports_an_unsafe_state_folder(load, env, projects, tmp_path):
    projects.add("app")
    cfg = load("")
    (tmp_path / "meminfo").write_text("MemAvailable: 99999999 kB\n")
    cfg.paths.state_file.parent.parent.mkdir(parents=True)
    cfg.paths.state_file.parent.symlink_to(tmp_path)
    results = levels(doctor.checks(cfg, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path))
    assert any(lvl == "error" and "not a folder owned by you" in m for m, lvl in results.items())


def test_doctor_reports_outdated_servers_and_missing_login(load, env, projects, tmp_path):
    from rc_shepherd.supervisor import LOGIN_ERROR
    projects.add("app")
    cfg = load("")
    (tmp_path / "meminfo").write_text("MemAvailable: 99999999 kB\n")
    cfg.paths.state_file.parent.mkdir(parents=True)
    cfg.paths.state_file.write_text(json.dumps({"pid": 1, "projects": [
        {"name": "app", "outdated": True, "claude_version": "2.1.0", "last_error": ""},
        {"name": "api", "outdated": False, "last_error": LOGIN_ERROR},
    ]}))

    def check(c):
        return levels(doctor.checks(c, env, run=healthy_run(), which=lambda b: "/bin/claude", proc_root=tmp_path))

    results = check(cfg)
    assert results["app: runs an older Claude Code (2.1.0): restarts once its sessions are idle"] == "warning"
    assert results[f"api: {LOGIN_ERROR}"] == "error"
    cfg = load('[supervisor]\nrestart_on_update = "off"\n')
    assert "app: runs an older Claude Code (2.1.0): rc-shepherd restart app" in check(cfg)
    cfg.paths.state_file.write_text("[]")
    assert not any("older" in m for m in check(cfg))
