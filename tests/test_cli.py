import io
import json
import os
import runpy
import signal
import sys

import pytest

from rc_shepherd import __version__, cli, service
from rc_shepherd.supervisor import restart_dir


def run_cli(env, *argv):
    out = io.StringIO()
    code = cli.main(list(argv), env=env, out=out)
    return code, out.getvalue()


def write_state(env, projects, pid=None):
    from rc_shepherd.config import default_state_file
    path = default_state_file(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": pid or os.getpid(), "config_file": "/c.toml", "projects": projects}))
    return path


@pytest.fixture(autouse=True)
def live_supervisor(monkeypatch):
    """State files in these tests hold made-up pids: treat them as a running supervisor."""
    pids = {"alive": True}
    monkeypatch.setattr(cli.procscan, "is_supervisor", lambda pid: pids["alive"])
    return pids


@pytest.fixture
def kills(monkeypatch):
    sent = []
    monkeypatch.setattr(cli.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


ALPHA = {"name": "alpha", "path": "/p/alpha", "pid": 12, "status": "running", "since": 900.0, "restarts": 2,
         "last_error": "", "restart_pending": True}
BETA = {"name": "beta", "path": "/p/beta", "pid": None, "status": "retry in 5s", "since": None, "restarts": 0,
        "last_error": "exited with code 1 after 3s", "restart_pending": False}


def test_status(env):
    write_state(env, [ALPHA, BETA])
    args = cli.build_parser().parse_args(["status"])
    out = io.StringIO()
    cfg = cli.load_config(None, env)
    assert cli.cmd_status(cfg, args, env, out, wall=lambda: 1000.0) == 0
    lines = out.getvalue().splitlines()
    assert lines[0] == f"supervisor pid {os.getpid()} · config /c.toml"
    assert lines[1].split(" · ") == ["alpha                   ", "running", "pid 12", "up 1m 40s", "2 restart(s)",
                                     "options changed: restart to apply"]
    assert lines[2].endswith("last: exited with code 1 after 3s")
    code, text = run_cli(env, "status", "--json")
    assert code == 0 and json.loads(text)["projects"][0]["name"] == "alpha"


def test_status_empty_and_not_running(env, capsys):
    assert run_cli(env, "status") == (1, "")
    assert "supervisor not running" in capsys.readouterr().err
    write_state(env, [])
    assert "no project served" in run_cli(env, "status")[1]


def test_list_and_dry_run(env, projects, home):
    projects.add("ok")
    projects.add("empty", transcripts=False)
    code, text = run_cli(env, "list")
    assert code == 0
    assert f"serve  {home / 'projects' / 'ok'}  (has Claude sessions)" in text
    assert f"skip   {home / 'projects' / 'empty'}  (no Claude sessions)" in text
    data = json.loads(run_cli(env, "list", "--json")[1])
    assert data[0]["options"] is None and data[1]["options"]["spawn"] == "same-dir"
    code, text = run_cli(env, "run", "--dry-run")
    assert text == f"cd {home / 'projects' / 'ok'} && claude remote-control --spawn same-dir --capacity 32 --name ok\n"


def test_list_and_dry_run_errors(env, home, capsys):
    (home / ".claude.json").write_text("broken")
    assert run_cli(env, "list")[0] == 1
    assert run_cli(env, "run", "--dry-run")[0] == 1
    assert capsys.readouterr().err.count("cannot read") == 2


def test_run_starts_supervisor(env, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.Supervisor, "run", lambda self: seen.setdefault("env", self.env))
    assert run_cli(env, "run") == (0, "")
    assert seen["env"] is env


def test_enable_disable(env, config_file, home, kills, projects):
    target = projects.add("app")
    code, text = run_cli(env, "enable", str(target))
    assert code == 0 and "added [[project]]" in text and "supervisor reloaded" not in text
    assert 'path = "~/projects/app"' in config_file.read_text()
    write_state(env, [], pid=4242)
    code, text = run_cli(env, "disable", "~/projects/app".replace("~", str(home)))
    assert code == 0 and "enabled = false" in config_file.read_text()
    assert (config_file.parent / "config.toml.bak").read_text().count("[[project]]") == 1
    assert kills == [(4242, signal.SIGHUP)] and "supervisor reloaded" in text


def test_enable_with_invalid_existing_config(env, config_file):
    config_file.write_text('[[project]]\npath = "/a"\nenabled = "x"\n')
    assert run_cli(env, "enable", "/z")[0] == service.CONFIG_EXIT


def test_enable_refuses_to_write_invalid_result(env, config_file, monkeypatch, capsys):
    from rc_shepherd.config import ConfigError

    def reject(data, paths):
        raise ConfigError("boom")

    monkeypatch.setattr(cli, "parse_config", reject)
    assert run_cli(env, "enable", "/a")[0] == 1
    assert "refusing to write an invalid configuration: boom" in capsys.readouterr().err
    assert not config_file.exists()


def test_signal_supervisor_edge_cases(env, monkeypatch):
    cfg = cli.load_config(None, env)
    assert cli._signal_supervisor(cfg, signal.SIGHUP) is False
    write_state(env, [], pid=999999)

    def gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(cli.os, "kill", gone)
    assert cli._signal_supervisor(cfg, signal.SIGHUP) is False


def test_restart(env, kills, capsys):
    path = write_state(env, [ALPHA, BETA], pid=4242)
    code, text = run_cli(env, "restart", "alpha")
    assert code == 0 and "restarting alpha" in text
    assert run_cli(env, "restart", "--all")[0] == 0
    assert kills == [(4242, signal.SIGUSR1)] * 2
    requests = [json.loads(p.read_text()) for p in sorted(restart_dir(path).iterdir())]
    assert {"action": "restart", "path": "/p/alpha"} in requests and {"action": "restart", "all": True} in requests
    assert run_cli(env, "restart", "nope")[0] == 1
    assert run_cli(env, "restart")[0] == 2
    err = capsys.readouterr().err
    assert "unknown project: nope" in err and "--all" in err


def test_reload(env, kills):
    path = write_state(env, [], pid=4242)
    assert "next restart" in run_cli(env, "reload")[1]
    assert "will restart" in run_cli(env, "reload", "--apply")[1]
    assert kills == [(4242, signal.SIGHUP), (4242, signal.SIGUSR1)]
    assert [json.loads(p.read_text()) for p in restart_dir(path).iterdir()] == [{"action": "apply"}]


def test_config_commands(env, config_file, capsys):
    assert "not found, using defaults" in run_cli(env, "config", "check")[1]
    assert run_cli(env, "config", "init")[0] == 0
    assert config_file.read_text().startswith("# rc-shepherd configuration")
    assert run_cli(env, "config", "init")[0] == 1
    assert "already exists" in capsys.readouterr().err
    assert run_cli(env, "config", "init", "--force")[0] == 0
    assert run_cli(env, "config", "check")[1] == f"configuration ok: {config_file}\n"
    assert json.loads(run_cli(env, "config", "show")[1])["defaults"]["spawn"] == "same-dir"
    config_file.write_text("nope = 1")
    assert run_cli(env, "config", "check")[0] == service.CONFIG_EXIT
    assert "invalid configuration" in capsys.readouterr().err


def test_status_and_restart_work_with_invalid_config(env, config_file, kills, capsys):
    config_file.write_text("nope = 1")
    write_state(env, [ALPHA], pid=4242)
    code, text = run_cli(env, "status")
    assert code == 0 and "alpha" in text
    assert run_cli(env, "restart", "alpha")[0] == 0 and kills == [(4242, signal.SIGUSR1)]
    assert run_cli(env, "reload")[0] == service.CONFIG_EXIT
    assert "invalid configuration" in capsys.readouterr().err


def test_doctor_and_service_commands(env, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.doctor, "checks", lambda cfg, env: [("ok", "fine")])
    assert run_cli(env, "doctor") == (0, "✓ fine\n")
    seen = []
    monkeypatch.setattr(cli.service, "install", lambda env, out, **kw: seen.append(("install", kw)) or 0)
    monkeypatch.setattr(cli.service, "uninstall", lambda env, out: seen.append(("uninstall",)) or 0)
    monkeypatch.setattr(cli.service, "passthrough", lambda a, f, everything: seen.append((a, f, everything)) or 0)
    assert run_cli(env, "service", "install", "--path", "/x", "--no-start")[0] == 0
    assert run_cli(env, "--config", str(tmp_path / "k.toml"), "service", "install")[0] == 0
    assert run_cli(env, "service", "uninstall")[0] == 0
    assert run_cli(env, "service", "logs", "-f")[0] == 0
    assert run_cli(env, "service", "logs", "--all")[0] == 0
    assert run_cli(env, "service", "status")[0] == 0
    assert seen == [
        ("install", {"path_env": "/x", "config": None, "start": False}),
        ("install", {"path_env": None, "config": tmp_path / "k.toml", "start": True}),
        ("uninstall",), ("logs", True, False), ("logs", False, True), ("status", False, False),
    ]


def test_status_shows_outdated_servers(env, config_file):
    write_state(env, [{**ALPHA, "restart_pending": False, "outdated": True}])
    assert "older Claude Code: restarts once its sessions are idle" in run_cli(env, "status")[1]
    config_file.write_text('[supervisor]\nrestart_on_update = "off"\n')
    assert "older Claude Code: restart to update" in run_cli(env, "status")[1]


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def purge_env(env, monkeypatch, config_file):
    config_file.write_text("")
    from rc_shepherd.config import default_state_file
    state_dir = default_state_file(env).parent
    state_dir.mkdir(parents=True)
    seen = []
    monkeypatch.setattr(cli.service, "uninstall", lambda env, out: seen.append(config_file.exists()) or 0)
    return config_file.parent, state_dir, seen


def test_uninstall_purge_with_yes(env, purge_env, tmp_path):
    config_dir, state_dir, seen = purge_env
    other = tmp_path / "elsewhere.toml"
    other.write_text("")
    code, text = run_cli(env, "--config", str(other), "service", "uninstall", "--purge", "--yes")
    assert code == 0 and seen == [False]  # the configuration is gone before the service stops
    assert not config_dir.exists() and not state_dir.exists() and other.exists()
    assert f"kept {other}" in text and f"removed {state_dir}" in text


def test_uninstall_purge_asks_first(env, purge_env, monkeypatch, capsys):
    config_dir, state_dir, seen = purge_env
    args = cli.build_parser().parse_args(["service", "uninstall", "--purge"])
    args.config_explicit = False
    cfg = cli.load_config(None, env)
    with pytest.raises(cli.CliError, match="cancelled"):
        cli.cmd_service(cfg, args, env, io.StringIO(), stdin=Tty("n\n"))
    assert seen == [] and config_dir.exists()
    assert f"remove {config_dir}, {state_dir}?" in capsys.readouterr().out
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("y\n"))
    assert run_cli(env, "service", "uninstall", "--purge")[0] == 2
    assert "add --yes" in capsys.readouterr().err
    assert cli.cmd_service(cfg, args, env, io.StringIO(), stdin=Tty("yes\n")) == 0
    assert seen == [False] and not config_dir.exists()
    with pytest.raises(cli.CliError):
        cli.cmd_service(cfg, args, env, io.StringIO(), stdin=Tty(""))
    assert "remove nothing else?" in capsys.readouterr().out


def test_completion_command(env, config_file, capsys):
    code, text = run_cli(env, "completion", "bash")
    assert code == 0 and text.startswith("# bash completion") and "complete -o filenames" in text
    assert run_cli(env, "completion", "zsh")[1].startswith("# zsh completion")
    assert run_cli(env, "completion")[0] == 2 and "give a shell" in capsys.readouterr().err
    assert run_cli(env, "completion", "--names") == (0, "")
    write_state(env, [ALPHA, BETA, {**ALPHA, "path": "/q/alpha"}])
    config_file.write_text("broken = [")  # names keep working with an invalid configuration
    assert run_cli(env, "completion", "--names")[1] == "alpha\nbeta\n"


def test_stale_state_is_never_signalled(env, kills, live_supervisor, capsys):
    write_state(env, [ALPHA], pid=4242)
    live_supervisor["alive"] = False  # the supervisor died and its pid may now be another process
    assert run_cli(env, "reload")[0] == 1 and kills == []
    assert "the state file is stale" in capsys.readouterr().err
    assert run_cli(env, "completion", "--names") == (0, "")
    from rc_shepherd.config import default_state_file
    default_state_file(env).write_text("[]")
    live_supervisor["alive"] = True
    assert run_cli(env, "status")[0] == 1


def test_unsafe_state_folder_is_refused(env, tmp_path, monkeypatch, capsys):
    from rc_shepherd.config import default_state_file
    folder = default_state_file(env).parent
    folder.parent.mkdir(parents=True)
    folder.symlink_to(tmp_path)  # e.g. prepared by another user
    assert run_cli(env, "status")[0] == 1 and "not a folder owned by you" in capsys.readouterr().err
    assert run_cli(env, "run")[0] == service.CONFIG_EXIT
    assert "refusing to use it" in capsys.readouterr().err


def test_main_defaults_and_module_entry(env, monkeypatch, capsys):
    monkeypatch.setattr(cli.os, "environ", env)
    assert cli.main(["config", "check"]) == 0
    assert "configuration ok" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["rc-shepherd", "--version"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("rc_shepherd", run_name="__main__")
    assert exc.value.code == 0 and f"rc-shepherd {__version__}" in capsys.readouterr().out


def test_read_version(tmp_path):
    from pathlib import Path

    import rc_shepherd
    copy = tmp_path / "copy"
    root = tmp_path / "root"
    root.write_text("1.2.3\n")
    assert rc_shepherd.read_version((copy, root)) == "1.2.3"
    copy.write_text("4.5.6\n")
    assert rc_shepherd.read_version((copy, root)) == "4.5.6"
    assert rc_shepherd.read_version((tmp_path / "none",)) == "unknown"
    repo = Path(rc_shepherd.__file__).resolve().parents[2]
    assert rc_shepherd.__version__ == (repo / ".version").read_text().strip()
