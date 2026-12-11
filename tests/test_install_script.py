# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""install.sh: argument and platform checks always run; a full install only with ROUSEABOUT_INTEGRATION=1
(it creates a virtual environment and downloads the build backend from PyPI, pinned by hash)."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"
SH = shutil.which("dash") or shutil.which("sh")
# Coverage: INSTALL_SH_RUNNER="kcov --include-path=$PWD/install.sh $PWD/coverage/install-sh" runs each call
# under kcov (see doc/development.md).
RUNNER = shlex.split(os.environ.get("INSTALL_SH_RUNNER", "")) or [SH]
RUNNER[0] = shutil.which(RUNNER[0]) or RUNNER[0]  # some tests run with a minimal PATH
PASSED_THROUGH = ("LD_LIBRARY_PATH",)  # lets a kcov unpacked outside the system find its libraries


def fake_bin(folder: Path, name: str, body: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "fakebin"
    fake_bin(bin_dir, "claude", "exit 0\n")
    outside = tmp_path / "cgroup"
    outside.write_text("0::/user.slice/user-1000.slice/session-3.scope\n")
    env = {"ROUSEABOUT_TTY": str(tmp_path / "no-tty"), "ROUSEABOUT_CGROUP": str(outside),
           "HOME": str(home), "PATH": f"{home}/.local/bin:{bin_dir}:{os.environ['PATH']}",
           "XDG_DATA_HOME": str(home / ".local" / "share"), "XDG_CONFIG_HOME": str(home / ".config"),
           "XDG_STATE_HOME": str(home / ".local" / "state"),
           "XDG_RUNTIME_DIR": str(tmp_path / "run"), "USER": "tester",
           "ROUSEABOUT_PYTHON": sys.executable}
    return home, bin_dir, env


def run(env, *args, script=SCRIPT, cwd=None):
    env = {**env, **{k: os.environ[k] for k in PASSED_THROUGH if k in os.environ}}
    return subprocess.run([*RUNNER, str(script), *args], env=env, capture_output=True, text=True, cwd=cwd,
                          stdin=subprocess.DEVNULL, timeout=600)


def test_help_and_bad_arguments(sandbox):
    _, _, env = sandbox
    result = run(env, "--help")
    assert result.returncode == 0 and "--uninstall" in result.stdout
    assert run(env, "--bogus").returncode == 2
    assert "--source needs a value" in run(env, "--source").stderr
    assert run(env, "--ref", "v1").returncode == 2  # gone: it installed from a remote repository


def test_refuses_other_systems_and_old_python(sandbox):
    _, bin_dir, env = sandbox
    fake_bin(bin_dir, "uname", "echo Darwin\n")
    result = run(env)
    assert result.returncode == 1 and "Linux only" in result.stderr
    (bin_dir / "uname").unlink()
    fake_bin(bin_dir, "oldpython", "exit 1\n")
    result = run({**env, "ROUSEABOUT_PYTHON": str(bin_dir / "oldpython")})
    assert result.returncode == 1 and "is not Python 3.11 or newer" in result.stderr


def tools(folder: Path, *names: str) -> str:
    """A PATH holding only these system tools (plus what the test adds)."""
    folder.mkdir(exist_ok=True)
    for name in names:
        os.symlink(shutil.which(name), folder / name)
    return str(folder)


def test_needs_a_checkout(sandbox, tmp_path):
    home, _, env = sandbox
    # A copy outside a checkout has nothing to install and no pinned build requirements.
    copy = tmp_path / "install.sh"
    copy.symlink_to(SCRIPT)
    minimal = tools(tmp_path / "tools", "uname", "dirname", "grep")
    result = run({**env, "PATH": minimal}, script=copy)
    assert result.returncode == 1 and "run install.sh from a checkout" in result.stderr
    # Not even with --source, nor next to a pyproject.toml without requirements/build.txt.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "rouseabout"\n')
    result = run({**env, "PATH": minimal}, "--source", str(ROOT), script=copy)
    assert result.returncode == 1 and "run install.sh from a checkout" in result.stderr
    assert not (home / ".local").exists()


BASIC = ("uname", "dirname", "grep", "mkdir", "rm")


def test_finds_a_recent_python(sandbox, tmp_path):
    _, _, env = sandbox
    del env["ROUSEABOUT_PYTHON"]
    path = tools(tmp_path / "tools", *BASIC)
    fake_bin(tmp_path / "tools", "python3", "exit 1\n")  # too old
    result = run({**env, "PATH": path})
    assert result.returncode == 1 and "Python 3.11 or newer is required" in result.stderr
    os.symlink(sys.executable, tmp_path / "tools" / "python3.12")
    result = run({**env, "PATH": path}, "--source", "git+https://example.invalid/rouseabout")
    assert result.returncode == 1 and "git is required" in result.stderr


def test_needs_venv_or_uv(sandbox, tmp_path):
    home, _, env = sandbox
    path = tools(tmp_path / "tools", *BASIC)
    fake_bin(tmp_path / "tools", "novenv", f'[ "$2" = venv ] && exit 1\nexec {sys.executable} "$@"\n')
    result = run({**env, "PATH": path, "ROUSEABOUT_PYTHON": str(tmp_path / "tools" / "novenv")})
    assert result.returncode == 1 and "install python3-venv (or uv)" in result.stderr
    assert "claude not found" in result.stderr and "systemctl not found" in result.stderr
    assert not (home / ".local" / "share" / "rouseabout" / "venv").exists()


def test_uninstall_without_installation(sandbox, tmp_path):
    home, bin_dir, env = sandbox
    config = home / ".config" / "rouseabout"
    config.mkdir(parents=True)
    runtime = tmp_path / "run" / "rouseabout"  # open.json and queued requests: replayed by a new install
    runtime.mkdir(parents=True)
    (runtime / "open.json").write_text("{}")
    hub_state = home / ".local" / "state" / "rouseabout"
    (hub_state / "hub").mkdir(parents=True)
    (hub_state / "hub" / "CLAUDE.md").write_text("x")
    (hub_state / "hub").chmod(0o500)  # as the supervisor leaves it
    result = run(env, "--uninstall")
    assert result.returncode == 0 and config.exists() and hub_state.exists()  # kept without --purge
    result = run(env, "--uninstall", "--purge")
    assert result.returncode == 1 and "cancelled" in result.stderr and config.exists()
    assert run(env, "--uninstall", "--purge", "--yes").returncode == 0
    assert not config.exists() and not hub_state.exists() and not runtime.exists()
    # Without XDG_RUNTIME_DIR, the runtime folder is /tmp/rouseabout-<uid>: a made-up uid here, so that
    # the test never touches a real one.
    uid = f"9{os.getpid()}{time.time_ns() % 10**6}"
    fake_bin(bin_dir, "id", f'[ "$1" = -u ] && echo {uid}\n')
    fallback = Path(f"/tmp/rouseabout-{uid}")
    fallback.mkdir()
    (fallback / "open.json").write_text("{}")
    try:
        no_runtime = {k: v for k, v in env.items() if k != "XDG_RUNTIME_DIR"}
        assert run(no_runtime, "--uninstall", "--purge", "--yes").returncode == 0
        assert not fallback.exists()
    finally:
        shutil.rmtree(fallback, ignore_errors=True)
        (bin_dir / "id").unlink()
    assert run(env, "--uninstall", "--purge", "--yes").returncode == 0  # nothing left to remove
    unit = home / ".config" / "systemd" / "user" / "rouseabout.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("")
    assert "another installation" in run(env, "--uninstall").stderr


integration = pytest.mark.skipif(os.environ.get("ROUSEABOUT_INTEGRATION") != "1",
                                 reason="set ROUSEABOUT_INTEGRATION=1")


def answer(tmp_path, text):
    tty = tmp_path / "tty"
    tty.write_text(text)
    return str(tty)


@integration
def test_full_install_upgrade_and_uninstall(sandbox, tmp_path):
    home, bin_dir, env = sandbox
    log = tmp_path / "systemctl.log"
    fake_bin(bin_dir, "systemctl", f'echo "$*" >> {log}\n[ "$2" = is-active ] && echo active\nexit 0\n')
    fake_bin(bin_dir, "loginctl", "echo yes\n")
    venv = home / ".local" / "share" / "rouseabout" / "venv"
    link = home / ".local" / "bin" / "rouseabout"
    completion = home / ".local" / "share" / "bash-completion" / "completions" / "rouseabout"
    unit = home / ".config" / "systemd" / "user" / "rouseabout.service"
    inside = tmp_path / "cgroup-in"
    inside.write_text("0::/user.slice/user@1000.service/app.slice/rouseabout.service\n")

    result = run(env, "--no-service")
    assert result.returncode == 0, result.stderr
    assert link.resolve() == (venv / "bin" / "rouseabout").resolve()
    assert completion.read_text().startswith("# bash completion") and not unit.exists()
    assert subprocess.run([str(link), "--version"], capture_output=True, text=True).stdout.startswith("rouseabout")

    result = run({**env, "ROUSEABOUT_TTY": answer(tmp_path, "n\n")})
    assert "Install and start the rouseabout user service now? [Y/n]" in result.stderr
    assert "service not installed" in result.stdout and not unit.exists()
    result = run({**env, "ROUSEABOUT_TTY": answer(tmp_path, "")})  # Enter: the default is yes
    assert result.returncode == 0, result.stderr
    assert f'"{venv}/bin/python' in unit.read_text() and "enable rouseabout.service" in log.read_text()

    log.write_text("")
    result = run(env)  # upgrade without a terminal: the running service is left alone
    assert result.returncode == 0 and "service not restarted" in result.stdout
    for text in ("", "nope\n"):  # the default is no: restarting interrupts sessions
        assert "service not restarted" in run({**env, "ROUSEABOUT_TTY": answer(tmp_path, text)}).stdout
    assert "restart" not in log.read_text()
    result = run({**env, "ROUSEABOUT_TTY": answer(tmp_path, "yes\n")})
    assert "service restarted" in result.stdout and "--user restart rouseabout.service" in log.read_text()
    result = run({**env, "ROUSEABOUT_CGROUP": str(inside)}, "--yes")
    assert "will disconnect" in result.stdout and "--no-block restart rouseabout.service" in log.read_text()

    # Same version from another commit of a git source (e.g. main, then a tag):
    # pip keeps an installed version unless forced, so the other commit must still be installed.
    repo = tmp_path / "repo"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", ".venv", "*cache*", "coverage"))
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "one"], check=True)
    subprocess.run([*git, "tag", "first"], check=True)
    cli_file = repo / "src" / "rouseabout" / "cli.py"
    cli_file.write_text(cli_file.read_text() + "\n# marker from another commit\n")
    subprocess.run([*git, "commit", "-q", "-am", "two"], check=True)
    installed = venv / "lib"
    for ref, marked in (("first", False), ("main", True), ("first", False)):
        result = run(env, "--no-service", "--source", f"git+file://{repo}@{ref}")
        assert result.returncode == 0, result.stderr
        text = next(installed.glob("python3*/site-packages/rouseabout/cli.py")).read_text()
        assert ("marker from another commit" in text) is marked, ref

    unit.write_text(unit.read_text().replace(str(venv), "/elsewhere"))
    assert "the service runs another installation" in run(env, "--yes").stderr
    # Uninstalling leaves another installation's unit, configuration and hub login alone.
    result = run(env, "--uninstall", "--purge", "--yes")
    assert result.returncode == 0 and "belongs to another installation" in result.stderr and unit.exists()
    assert not link.exists() and not completion.exists() and not venv.parent.exists()
    result = run(env, "--yes")  # this one again, the unit back to it
    assert result.returncode == 0, result.stderr
    unit.write_text(unit.read_text().replace("/elsewhere", str(venv)))
    result = run({**env, "ROUSEABOUT_TTY": answer(tmp_path, "\n")}, "--uninstall", "--purge")
    assert result.returncode == 1 and "cancelled" in result.stderr and unit.exists()
    result = run(env, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert not unit.exists() and not link.exists() and not completion.exists() and not venv.parent.exists()


@integration
@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_install_with_uv_when_venv_is_missing(sandbox, tmp_path):
    home, bin_dir, env = sandbox
    fake_bin(bin_dir, "novenv", f'[ "$2" = venv ] && exit 1\nexec {sys.executable} "$@"\n')
    fake_bin(bin_dir, "systemctl", "exit 0\n")
    fake_bin(bin_dir, "loginctl", "echo yes\n")
    env = {**env, "ROUSEABOUT_PYTHON": str(bin_dir / "novenv"),
           "PATH": env["PATH"].replace(f"{home}/.local/bin:", "")}
    result = run(env, "--yes")
    assert result.returncode == 0, result.stderr
    assert "is not in PATH" in result.stderr and "service installed" in result.stdout
    venv = home / ".local" / "share" / "rouseabout" / "venv"
    assert not (venv / "bin" / "pip").exists() and (venv / "bin" / "rouseabout").exists()
    (home / ".config" / "rouseabout").mkdir(parents=True)
    result = run(env, "--uninstall", "--purge", "--yes")
    assert result.returncode == 0 and not venv.parent.exists() and not (home / ".config" / "rouseabout").exists()
    assert not (home / ".config" / "systemd" / "user" / "rouseabout.service").exists()


@integration
def test_build_backend_must_match_its_pinned_hash(sandbox, tmp_path):
    home, _, env = sandbox
    repo = tmp_path / "repo"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", ".venv", "*cache*", "coverage"))
    # A link, as kcov only measures install.sh itself: a copy would overwrite its report with an empty one.
    (repo / "install.sh").unlink()
    (repo / "install.sh").symlink_to(SCRIPT)
    build = repo / "requirements" / "build.txt"
    build.write_text(re.sub(r"sha256:[0-9a-f]{64}", "sha256:" + "0" * 64, build.read_text()))
    result = run(env, "--no-service", script=repo / "install.sh")
    assert result.returncode != 0 and "HASHES" in result.stderr.upper()
    assert not (home / ".local" / "bin" / "rouseabout").exists()


@integration
def test_uninstall_keeps_the_hub_when_data_and_state_share_a_folder(sandbox):
    """With XDG_DATA_HOME = XDG_STATE_HOME, the venv and the hub's data share one folder."""
    home, bin_dir, env = sandbox
    fake_bin(bin_dir, "systemctl", "exit 0\n")
    fake_bin(bin_dir, "loginctl", "echo yes\n")
    shared = home / ".local" / "state"
    env = {**env, "XDG_DATA_HOME": str(shared)}
    assert run(env, "--no-service").returncode == 0
    login = shared / "rouseabout" / "claude" / ".credentials.json"
    login.parent.mkdir(parents=True)
    login.write_text("{}")
    (shared / "rouseabout" / "hub").mkdir()
    (shared / "rouseabout" / "hub").chmod(0o500)
    result = run(env, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert login.exists() and not (shared / "rouseabout" / "venv").exists()  # the hub's login is kept
