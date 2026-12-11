# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""install.py against releases served on 127.0.0.1, with stand-ins for rouseabout and systemctl
(scripts that record what they are asked). The same installer runs end to end, with the real
executables and systemd, in the podman harness (tests/system/installer_scenario.py)."""

import functools
import hashlib
import http.server
import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("install", ROOT / "install.py")
installer = importlib.util.module_from_spec(_spec)
sys.modules["install"] = installer
_spec.loader.exec_module(installer)

FAKE_ROUSEABOUT = """#!{python}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["rouseabout", *args]) + "\\n")
env = os.environ
if args == ["--version"]:
    print(env.get("FAKE_VERSION_TEXT", "rouseabout {version}"))
elif args == ["completion", "bash"]:
    if env.get("FAKE_COMPLETION") == "fail":
        print("no completion", file=sys.stderr)
        sys.exit(1)
    print("complete -F _rouseabout rouseabout")
elif args == ["login"]:
    print("logging in", flush=True)
    sys.exit(int(env.get("FAKE_LOGIN_EXIT", "0")))
elif args == ["login", "--check"]:
    print(env.get("FAKE_CHECK_OUT", "ok: everything"))
    sys.exit(int(env.get("FAKE_CHECK_EXIT", "0")))
elif args[:2] == ["service", "install"]:
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "rouseabout.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"ExecStart={{sys.argv[0]}}\\n{{env.get('FAKE_UNIT_EXTRA', '')}}")
    print(f"wrote {{unit}}")
    sys.exit(int(env.get("FAKE_SERVICE_EXIT", "0")))
elif args[:2] == ["service", "uninstall"]:
    (Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "rouseabout.service").unlink(missing_ok=True)
    sys.exit(int(env.get("FAKE_UNINSTALL_EXIT", "0")))
elif args == ["status", "--json"]:
    print(env.get("FAKE_STATUS", '{{"projects": []}}'))
elif args == ["doctor"]:
    print("doctor: fine")
"""

FAKE_SYSTEMCTL = """#!{python}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path(os.environ["FAKE_SYSTEMD"])
data = json.loads(state.read_text()) if state.exists() else {{"active": False, "pid": 0}}
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["systemctl", *args]) + "\\n")
verb = [a for a in args if not a.startswith("-")][0]
if verb in os.environ.get("FAKE_SYSTEMCTL_FAIL", "").split(","):
    sys.exit(1)
if verb == "show":
    print(f"ActiveState={{'active' if data['active'] else 'inactive'}}\\nMainPID={{data['pid']}}")
elif verb in ("start", "restart"):
    data = {{"active": True, "pid": data["pid"] + 1}}
elif verb == "disable":
    data = {{"active": False, "pid": 0}}
state.write_text(json.dumps(data))
"""


class Releases(http.server.SimpleHTTPRequestHandler):
    latest = "/releases/tag/v1.2.0"  # where /releases/latest leads; "" answers 200 (nothing published)

    def send_head(self):
        if self.path == "/hop":  # a redirect on this machine: followed
            self.send_response(302)
            self.send_header("Location", "/big")
            self.end_headers()
            return None
        if self.path == "/releases/latest":
            if self.latest == "404":
                self.send_error(404)
                return None
            self.send_response(302 if self.latest else 200)
            if self.latest:
                self.send_header("Location", self.latest)
            self.end_headers()
            return None
        return super().send_head()

    def log_message(self, *args):
        pass


@pytest.fixture
def served(tmp_path):
    root = tmp_path / "srv"
    root.mkdir()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Releases, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Releases.latest = "/releases/tag/v1.2.0"
    yield root, f"http://127.0.0.1:{server.server_address[1]}/releases"
    server.shutdown()
    server.server_close()


def executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def publish(root: Path, version: str, arch: str = "amd64", digest: str | None = None, text: str | None = None):
    folder = root / "releases" / "download" / f"v{version}"
    asset = executable(folder / f"rouseabout-linux-{arch}",
                       text or FAKE_ROUSEABOUT.format(python=sys.executable, version=version))
    digest = digest or hashlib.sha256(asset.read_bytes()).hexdigest()
    (folder / "SHA256SUMS.txt").write_text(f"{digest}  rouseabout-linux-{arch}\nnot a line\n")
    return asset


@pytest.fixture
def machine(tmp_path, monkeypatch, served):
    """A home folder, a PATH with claude and systemctl, and releases 1.1.0 and 1.2.0 (the latest)."""
    root, url = served
    home = tmp_path / "home"
    tools = tmp_path / "tools"
    executable(tools / "systemctl", FAKE_SYSTEMCTL.format(python=sys.executable))
    executable(tools / "claude", "#!/bin/sh\nexit 0\n")
    log = tmp_path / "calls.log"
    for key in ("XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_STATE_HOME", "ROUSEABOUT_TTY", "ROUSEABOUT_CGROUP"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("PATH", f"{tools}:{home / '.local' / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("ROUSEABOUT_RELEASES", url)
    monkeypatch.setenv("ROUSEABOUT_CGROUP", str(tmp_path / "cgroup"))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_SYSTEMD", str(tmp_path / "systemd.json"))
    monkeypatch.setattr(installer, "check_platform", lambda: "amd64")
    for version in ("1.1.0", "1.2.0"):
        publish(root, version)

    class Machine:
        pass

    m = Machine()
    m.root, m.url, m.home, m.tools, m.log = root, url, home, tools, log
    m.binary = home / ".local" / "bin" / "rouseabout"
    m.unit = home / ".config" / "systemd" / "user" / "rouseabout.service"
    m.paths = installer.Paths(dict(os.environ))
    m.calls = lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    m.systemd = lambda: json.loads((tmp_path / "systemd.json").read_text())
    return m


def main(capfd, *argv):
    code = installer.main(list(argv))
    captured = capfd.readouterr()
    return code, captured.out + captured.err


@pytest.fixture
def tty(tmp_path, monkeypatch):
    """A terminal that answers with what the test writes into it."""
    master, slave = os.openpty()
    monkeypatch.setenv("ROUSEABOUT_TTY", os.ttyname(slave))

    def answer(text: str):
        os.write(master, text.encode())

    yield answer
    os.close(master)
    os.close(slave)


def test_fresh_install_then_nothing_to_do(machine, capfd, tty):
    code, out = main(capfd)
    assert code == 0, out
    assert installer.run_version(machine.binary) == "1.2.0" and not machine.binary.is_symlink()
    assert "rouseabout 1.2.0 for linux-amd64, from " in out and f"installed rouseabout 1.2.0: {machine.binary}" in out
    record = json.loads(machine.paths.record.read_text())
    assert record == {"version": "1.2.0", "sha256": installer.sha256_of(machine.binary), "path": str(machine.binary)}
    assert machine.paths.completion.read_text() == "complete -F _rouseabout rouseabout\n"
    assert "service started" in out and machine.systemd() == {"active": True, "pid": 1}
    assert "doctor: fine" in out and "Next: trust your projects" in out
    calls = [c for c in machine.calls() if c[0] == "rouseabout" and c[1] != "--version"]
    assert calls == [["rouseabout", "completion", "bash"], ["rouseabout", "login"],
                     ["rouseabout", "service", "install", "--no-start"], ["rouseabout", "doctor"]]
    # Again: the same executable, completion and unit; the service runs: left alone.
    machine.log.unlink()
    code, out = main(capfd)
    assert code == 0 and "rouseabout 1.2.0 is already installed" in out and "bash completion" not in out
    assert "the service runs this version already: left alone" in out and machine.systemd()["pid"] == 1
    assert not any(c[:2] == ["systemctl", "restart"] for c in machine.calls())


def test_upgrade_restarts_unless_sessions_work(machine, capfd, monkeypatch, tty):
    assert main(capfd, "--version", "1.1.0")[0] == 0
    # A new executable, nothing working: restarted.
    code, out = main(capfd)
    assert code == 0 and "installed rouseabout 1.2.0" in out and "service restarted on the new executable" in out
    assert machine.systemd()["pid"] == 2
    # A working session: asked, answered no.
    monkeypatch.setenv("FAKE_STATUS", json.dumps({"projects": [
        {"label": "hub", "hub": True, "pid": 1, "idle_since": None},
        {"label": "api", "pid": 7, "idle_since": None}, {"label": "web", "pid": 8, "idle_since": 5.0},
        {"label": "off", "pid": None, "idle_since": None}, "junk"]}))
    tty("n\n")
    code, out = main(capfd, "--version", "1.1.0")
    assert code == 0 and "service not restarted: it still runs the previous one" in out
    assert machine.systemd()["pid"] == 2
    # Its unit changed (another PATH, say), and the person says yes this time.
    monkeypatch.setenv("FAKE_UNIT_EXTRA", "Environment=PATH=/other")
    tty("y\n")
    code, out = main(capfd, "--version", "1.1.0")
    assert code == 0 and "service restarted on its new unit" in out and machine.systemd()["pid"] == 3
    # --yes: no question; and status that cannot be read counts as unknown, not as idle.
    monkeypatch.setenv("FAKE_STATUS", "not json")
    code, out = main(capfd, "--yes")
    assert code == 0 and "service restarted on the new executable" in out and machine.systemd()["pid"] == 4
    monkeypatch.delenv("ROUSEABOUT_TTY")
    code, out = main(capfd, "--version", "1.1.0", "--no-login")
    assert code == 0 and "Sessions of some projects (unknown)" not in out  # no terminal: no question
    assert "service not restarted" in out


def test_restart_from_inside_the_service(machine, capfd, tmp_path, tty):
    assert main(capfd, "--version", "1.1.0")[0] == 0
    (tmp_path / "cgroup").write_text("0::/user.slice/user@1000.service/app.slice/rouseabout.service\n")
    code, out = main(capfd)
    assert code == 0 and "this session is served by it and will disconnect, then reattach" in out
    assert ["systemctl", "--user", "--no-block", "restart", "rouseabout.service"] in machine.calls()


def test_service_failures(machine, capfd, monkeypatch, tty):
    monkeypatch.setenv("FAKE_SERVICE_EXIT", "1")
    code, out = main(capfd)
    assert code == 1 and "rouseabout service install failed" in out
    monkeypatch.delenv("FAKE_SERVICE_EXIT")
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "start")
    code, out = main(capfd)
    assert code == 1 and "the service did not start: see `journalctl --user -u rouseabout.service`" in out
    monkeypatch.delenv("FAKE_SYSTEMCTL_FAIL")
    assert main(capfd)[0] == 0
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "restart")
    code, out = main(capfd, "--version", "1.1.0")
    assert code == 1 and "the service did not restart" in out
    monkeypatch.setenv("PATH", f"{machine.home / '.local' / 'bin'}:/nonexistent")
    (machine.tools / "claude").rename(machine.home / ".local" / "bin" / "claude")
    code, out = main(capfd)
    assert code == 1 and "systemctl not found" in out


def test_login(machine, capfd, monkeypatch, tty):
    monkeypatch.setenv("FAKE_LOGIN_EXIT", "1")
    code, out = main(capfd)
    assert code == 1 and "rouseabout login did not finish: the service was not installed" in out
    assert not machine.unit.exists()
    monkeypatch.delenv("ROUSEABOUT_TTY")  # no terminal: login --check decides
    monkeypatch.setenv("FAKE_CHECK_EXIT", "1")
    monkeypatch.setenv("FAKE_CHECK_OUT", "ok: Remote Control for the hub\nmissing: the hub's Claude login")
    code, out = main(capfd)
    assert code == 1 and "no terminal to log in with" in out and "\n  missing: the hub's Claude login\n" in out
    assert "ok: Remote Control" not in out and "add --no-login" in out
    monkeypatch.setenv("FAKE_CHECK_OUT", "")  # an older rouseabout, without --check
    code, out = main(capfd)
    assert code == 1 and "can run it without its Claude login" not in out and "login: Run this installer" in out
    monkeypatch.setenv("FAKE_CHECK_EXIT", "0")
    code, out = main(capfd)
    assert code == 0 and "the hub and you are logged in to Claude (rouseabout login --check)" in out
    code, out = main(capfd, "--no-login", "--no-service", "--version", "1.1.0")
    assert code == 0 and "not logging in (--no-login)" in out
    assert "service left alone (--no-service): restart it to use 1.1.0" in out


def test_checks_before_anything(machine, capfd, monkeypatch, served):
    root, _ = served
    (machine.tools / "claude").unlink()
    code, out = main(capfd)
    assert code == 1 and "Claude Code (claude) is not installed. Install it first: curl -fsSL" in out
    assert not machine.binary.exists()
    code, out = main(capfd, "--no-login", "--no-service")
    assert code == 0 and machine.binary.exists()  # only the executable: no Claude Code needed
    machine.binary.unlink()
    executable(machine.tools / "claude", "#!/bin/sh\n")
    code, out = main(capfd, "--version", "not-a-version")
    assert code == 1 and "not a version: not-a-version" in out
    code, out = main(capfd, "--version", "9.9.9")
    assert code == 1 and "no release 9.9.9 with executables: see " in out
    publish(root, "1.3.0", arch="arm64")
    code, out = main(capfd, "--version", "1.3.0")
    assert code == 1 and "release 1.3.0 has no rouseabout-linux-amd64 in its SHA256SUMS.txt" in out
    publish(root, "1.4.0", digest="0" * 64)
    code, out = main(capfd, "--version", "v1.4.0")
    assert code == 1 and "does not match its SHA256SUMS.txt" in out and "nothing was changed" in out
    publish(root, "1.5.0", text=FAKE_ROUSEABOUT.format(python=sys.executable, version="1.4.9"))
    code, out = main(capfd, "--version", "1.5.0")
    assert code == 1 and "reports version 1.4.9: nothing was changed" in out and not machine.binary.exists()
    assert not list(machine.binary.parent.glob(".rouseabout-*"))  # no download left behind


def test_what_is_there_already(machine, capfd, monkeypatch, tty):
    bin_dir = machine.binary.parent
    bin_dir.mkdir(parents=True)
    # Installed with uv, or pipx: theirs.
    for tool, target in (("uv", machine.home / ".local/share/uv/tools/rouseabout/bin/rouseabout"),
                         ("pipx", machine.home / ".local/share/pipx/venvs/rouseabout/bin/rouseabout")):
        machine.binary.symlink_to(target)
        code, out = main(capfd)
        assert code == 1 and f"rouseabout is installed with {tool}" in out and machine.binary.is_symlink()
        code, out = main(capfd, "--uninstall")
        assert code == 1 and f"`{tool} uninstall rouseabout`" in out
        machine.binary.unlink()
    machine.binary.symlink_to("/usr/bin/true")
    code, out = main(capfd)
    assert code == 1 and "is in the way (a link to /usr/bin/true)" in out
    machine.binary.unlink()
    machine.binary.mkdir()
    code, out = main(capfd)
    assert code == 1 and "is in the way (not a file)" in out
    machine.binary.rmdir()
    executable(machine.binary, "#!/bin/sh\necho something else\n")
    code, out = main(capfd)
    assert code == 1 and "is in the way (not rouseabout)" in out
    code, out = main(capfd, "--uninstall")
    assert code == 1 and "is not rouseabout (not rouseabout): nothing removed" in out
    # Put there by hand (the documentation showed how): taken over.
    publish(machine.root, "1.0.0")
    machine.binary.write_bytes((machine.root / "releases/download/v1.0.0/rouseabout-linux-amd64").read_bytes())
    code, out = main(capfd)
    assert code == 0 and "installed rouseabout 1.2.0" in out


def test_replaces_an_install_sh_installation(machine, capfd, tty):
    venv = machine.paths.legacy_venv
    legacy = executable(venv / "bin" / "rouseabout", FAKE_ROUSEABOUT.format(python=sys.executable, version="0.9.0"))
    machine.binary.parent.mkdir(parents=True)
    machine.binary.symlink_to(legacy)
    machine.unit.parent.mkdir(parents=True)
    machine.unit.write_text(f"ExecStart={venv}/bin/python -m rouseabout run\n")
    (machine.home / "systemd.json").write_text("")
    code, out = main(capfd)
    assert code == 0 and not machine.binary.is_symlink() and installer.run_version(machine.binary) == "1.2.0"
    assert not venv.exists() and f"removed install.sh's virtual environment: {venv}" in out
    assert machine.unit.read_text().startswith(f"ExecStart={machine.binary}")
    # Its uninstall, with what install.sh left: the link and the environment.
    legacy = executable(venv / "bin" / "rouseabout", FAKE_ROUSEABOUT.format(python=sys.executable, version="0.9.0"))
    machine.binary.unlink()
    machine.binary.symlink_to(legacy)
    code, out = main(capfd, "--uninstall")
    assert code == 0 and not machine.binary.is_symlink() and not machine.binary.exists() and not venv.exists()


def test_uninstall(machine, capfd, monkeypatch, tty):
    assert main(capfd)[0] == 0
    config = machine.home / ".config" / "rouseabout"
    config.mkdir()
    code, out = main(capfd, "--uninstall")
    assert code == 0 and not machine.binary.exists() and not machine.unit.exists()
    assert not machine.paths.completion.exists() and not machine.paths.record.exists()
    assert config.exists() and f"rouseabout uninstalled (kept: {config}" in out
    assert ["rouseabout", "service", "uninstall"] in machine.calls()
    code, out = main(capfd, "--uninstall")  # nothing left
    assert code == 0 and "removed" not in out
    # Nothing installed, but a unit and folders left behind: removed by hand, with --purge.
    machine.unit.write_text("[Service]\n")
    state = machine.home / ".local" / "state" / "rouseabout"
    (state / "hub" / "inner").mkdir(parents=True)
    (state / "hub" / "CLAUDE.md").write_text("x")
    (state / "hub" / "inner").chmod(0o500)
    (state / "hub").chmod(0o500)  # the hub's folder is read-only
    runtime = Path(f"/tmp/rouseabout-{os.getuid()}")
    tty("n\n")
    code, out = main(capfd, "--uninstall", "--purge")
    assert code == 1 and "cancelled" in out and config.exists()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(machine.home / "run"))  # no runtime folder there
    tty("y\n")
    code, out = main(capfd, "--uninstall", "--purge")
    assert code == 0 and not machine.unit.exists() and not config.exists() and not state.exists()
    assert "rouseabout uninstalled\n" in out and str(runtime) not in out
    assert ["systemctl", "--user", "disable", "--now", "rouseabout.service"] in machine.calls()
    # With the executable, --purge goes through `rouseabout service uninstall --purge`; its failure stops all.
    monkeypatch.delenv("ROUSEABOUT_TTY")
    assert main(capfd, "--no-login")[0] == 0
    code, out = main(capfd, "--uninstall", "--purge")
    assert code == 1 and "add --yes to confirm without a terminal" in out
    monkeypatch.setenv("FAKE_UNINSTALL_EXIT", "1")
    code, out = main(capfd, "--uninstall", "--purge", "--yes")
    assert code == 1 and "rouseabout service uninstall failed" in out and machine.binary.exists()
    monkeypatch.delenv("FAKE_UNINSTALL_EXIT")
    machine.paths.record.parent.joinpath("other").write_text("kept")
    code, out = main(capfd, "--uninstall", "--purge", "--yes")
    assert code == 0 and ["rouseabout", "service", "uninstall", "--purge", "--yes"] in machine.calls()
    assert machine.paths.record.parent.exists()  # not empty: left


def test_completion_and_path(machine, capfd, monkeypatch, tty):
    monkeypatch.setenv("FAKE_COMPLETION", "fail")
    monkeypatch.setenv("PATH", f"{machine.tools}:/usr/bin:/bin")
    code, out = main(capfd, "--bin-dir", str(machine.home / "apps"))
    assert code == 0 and "warning: no bash completion: no completion" in out
    assert f"warning: {machine.home / 'apps'} is not in your PATH" in out
    assert (machine.home / "apps" / "rouseabout").exists()


def test_latest_release(machine, capfd, served):
    _, url = served
    Releases.latest = "/releases/tag/vnope"
    with pytest.raises(installer.InstallError, match="leads to /releases/tag/vnope"):
        installer.latest_version(url)
    Releases.latest = ""
    with pytest.raises(installer.InstallError, match="no release is published yet"):
        installer.latest_version(url)
    Releases.latest = "404"
    with pytest.raises(installer.InstallError, match=r"cannot find the latest release .*HTTP 404"):
        installer.latest_version(url)
    with pytest.raises(installer.InstallError, match=r"cannot find the latest release .*refused"):
        installer.latest_version("http://127.0.0.1:9/releases")


def test_downloads(served, tmp_path, monkeypatch):
    root, url = served
    (root / "big").write_bytes(b"x" * 100)
    assert installer.fetch(url.rsplit("/", 1)[0] + "/big", 100) == b"x" * 100
    assert installer.fetch(url.rsplit("/", 1)[0] + "/hop", 100) == b"x" * 100
    with pytest.raises(installer.InstallError, match="is larger than expected"):
        installer.fetch(url.rsplit("/", 1)[0] + "/big", 99)
    with pytest.raises(installer.InstallError, match=r"cannot download .*refused"):
        installer.fetch("http://127.0.0.1:9/x", 10)
    for bad in ("http://example.com/x", "ftp://127.0.0.1/x", "file:///etc/passwd"):
        with pytest.raises(installer.InstallError, match="HTTPS only"):
            installer.check_url(bad)
    installer.check_url("https://github.com/x")
    # Redirects: followed to HTTPS only.
    handler = installer._Redirects(follow=True)
    with pytest.raises(installer.InstallError, match="HTTPS only"):
        handler.redirect_request(None, None, 302, "Found", {}, "http://example.com/x")
    assert installer._Redirects(follow=False).redirect_request(None, None, 302, "Found", {}, "https://x") is None



def test_release_sums_other_failures(monkeypatch):
    def failing(url, limit):
        raise installer.InstallError(f"cannot download {url}: HTTP 403")

    monkeypatch.setattr(installer, "fetch", failing)
    with pytest.raises(installer.InstallError, match="HTTP 403"):
        installer.release_sums("https://x", "1.0.0")


def test_platform(monkeypatch):
    assert installer.check_platform("linux", "x86_64", "glibc 2.41") == "amd64"
    assert installer.check_platform("linux", "aarch64", "glibc 2.39") == "arm64"
    with pytest.raises(installer.InstallError, match="Linux only"):
        installer.check_platform("darwin", "arm64", "glibc 2.41")
    with pytest.raises(installer.InstallError, match="no executable for riscv64"):
        installer.check_platform("linux", "riscv64", "glibc 2.41")
    with pytest.raises(installer.InstallError, match=r"need glibc 2\.39 or newer \(glibc 2\.35 here\)"):
        installer.check_platform("linux", "x86_64", "glibc 2.35")
    with pytest.raises(installer.InstallError, match=r"\(not glibc here\)"):
        installer.check_platform("linux", "x86_64", None)
    assert installer.check_platform("linux", "x86_64") == "amd64"  # this machine's glibc

    def no_confstr(name):
        raise ValueError(name)

    monkeypatch.setattr(installer.os, "confstr", no_confstr)
    with pytest.raises(installer.InstallError, match="not glibc"):
        installer.check_platform("linux", "x86_64")
    monkeypatch.setattr(installer.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(installer.sys, "platform", "linux")
    with pytest.raises(installer.InstallError, match="not glibc"):
        installer.check_platform()


def test_claude_and_versions(tmp_path):
    home = tmp_path / "home"
    assert installer.find_claude({"PATH": str(tmp_path)}, home) is None
    local = executable(home / ".claude" / "local" / "claude", "#!/bin/sh\n")
    assert installer.find_claude({"PATH": str(tmp_path)}, home) == str(local)
    native = executable(home / ".local" / "bin" / "claude", "#!/bin/sh\n")
    assert installer.find_claude({"PATH": str(tmp_path)}, home) == str(native)
    on_path = executable(tmp_path / "claude", "#!/bin/sh\n")
    assert installer.find_claude({"PATH": str(tmp_path)}, home) == str(on_path)
    assert installer.run_version(tmp_path / "missing") is None
    assert installer.run_version(executable(tmp_path / "v", "#!/bin/sh\necho rouseabout 1.0.0\nexit 1\n")) is None
    assert installer.sha256_of(tmp_path / "missing") is None
    paths = installer.Paths({"HOME": str(home)})
    assert installer.read_record(paths) == {}
    paths.record.parent.mkdir(parents=True)
    paths.record.write_text("[1]")
    assert installer.read_record(paths) == {}
    paths.record.write_text("{")
    assert installer.read_record(paths) == {}


def test_paths_and_terminal(tmp_path, monkeypatch):
    paths = installer.Paths({"HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "d"),
                             "XDG_CONFIG_HOME": str(tmp_path / "c"), "XDG_STATE_HOME": str(tmp_path / "s"),
                             "XDG_RUNTIME_DIR": str(tmp_path / "r")}, "~/apps")
    assert paths.binary == Path("~/apps/rouseabout").expanduser() and paths.unit.parent == tmp_path / "c/systemd/user"
    assert (paths.record, paths.state, paths.runtime) == (tmp_path / "d/rouseabout/installer.json",
                                                         tmp_path / "s/rouseabout", tmp_path / "r/rouseabout")
    assert installer.open_tty({"ROUSEABOUT_TTY": str(tmp_path / "none")}) is None
    assert installer.ask(None, "really?", True) is True
    master, slave = os.openpty()
    try:
        tty = installer.open_tty({"ROUSEABOUT_TTY": os.ttyname(slave)})
        os.write(master, b"\n")
        assert installer.ask(tty, "really?", False) is False  # Enter: the default
        os.write(master, b"yes\n")
        assert installer.ask(tty, "really?", False) is True
        tty.close()
    finally:
        os.close(master)
        os.close(slave)
    assert installer.inside_unit(str(tmp_path / "missing")) is False


def test_main(capfd, monkeypatch, machine):
    assert main(capfd, "--purge") == (2, "error: --purge goes with --uninstall\n")
    monkeypatch.delenv("HOME")
    assert main(capfd) == (1, "error: HOME is not set\n")
    monkeypatch.setattr(installer, "MIN_PYTHON", (99, 0))
    assert main(capfd) == (1, "error: the installer needs Python 99.0 or newer\n")
    monkeypatch.setattr(installer, "MIN_PYTHON", (3, 11))
    monkeypatch.setenv("HOME", str(machine.home))

    def interrupted(args, env, paths):
        raise KeyboardInterrupt

    monkeypatch.setattr(installer, "install", interrupted)
    assert main(capfd) == (130, "\ncancelled\n")


def test_runs_as_a_script_from_stdin(tmp_path):
    """The README's command: the file comes on stdin (python3 -)."""
    done = subprocess.run([sys.executable, "-", "--help"], input=(ROOT / "install.py").read_text(),
                          capture_output=True, text=True)
    assert done.returncode == 0 and "Install rouseabout in one command" in done.stdout
