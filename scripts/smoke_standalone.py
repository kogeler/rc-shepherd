#!/usr/bin/env python3
"""Smoke-test a built standalone executable: it starts, serves a project and stops cleanly.

Never starts a real `claude`: a fake one (a shell script) stands in for it. Every
mode uses its own temporary home folder, configuration and state.

    smoke_standalone.py EXECUTABLE --version X.Y.Z [--systemd] [--service]

  (always)    --version, --help, `config init` and `config check`, then `run` in the
              foreground: the project is served, SIGTERM stops the server and the supervisor;
  --systemd   the same `run` as a transient systemd user unit (systemd-run --user);
  --service   `service install` writes and starts the real rc-shepherd.service of this
              user, which is removed afterwards. Only on a throwaway CI machine: it also
              writes ~/.claude.json there.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FAKE_CLAUDE = """#!/bin/sh
case "$1" in
    --version) echo "9.9.9 (Claude Code)"; exit 0 ;;
    remote-control) ;;
    *) echo '{"loggedIn": true}'; exit 0 ;;
esac
printf '%s\\n' "$*" >> "$FAKE_LOG"
printf 'LD_LIBRARY_PATH=%s\\n' "${LD_LIBRARY_PATH-<unset>}" >> "$FAKE_LOG"
printf '\\033[1A\\033[J· Ready · smoke\\n'
exec sleep 300
"""


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def wait_for(what: str, check, timeout: float = 30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(0.2)
    fail(f"timed out waiting for {what}")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return Path(f"/proc/{pid}").exists() and "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]


class Sandbox:
    """A home folder with one trusted Claude project, a fake claude and a configuration."""

    def __init__(self, root: Path, home: Path | None = None):
        self.root = root
        self.home = home or root / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.claude = root / "bin" / "claude"
        self.claude.parent.mkdir()
        self.claude.write_text(FAKE_CLAUDE)
        self.claude.chmod(0o755)
        self.log = root / "fake.log"
        self.config = root / "config.toml"
        self.config.write_text(
            f'[discovery]\nmode = "list"\n\n[supervisor]\nclaude_bin = "{self.claude}"\nstop_timeout = "5s"\n'
        )
        self.runtime = root / "run"
        self.runtime.mkdir(mode=0o700)
        self.add_project("smoke-app")

    def add_project(self, name: str) -> None:
        """A trusted project folder, declared in the configuration."""
        project = self.root / "projects" / name
        project.mkdir(parents=True)
        claude_json = self.home / ".claude.json"
        data = json.loads(claude_json.read_text()) if claude_json.exists() else {}
        data.setdefault("projects", {})[str(project)] = {"hasTrustDialogAccepted": True}
        claude_json.write_text(json.dumps(data))
        with self.config.open("a") as config:
            config.write(f'\n[[project]]\npath = "{project}"\nenv = {{ FAKE_LOG = "{self.log}" }}\n')

    def env(self) -> dict[str, str]:
        return {"HOME": str(self.home), "USER": os.environ.get("USER", "runner"), "PATH": "/usr/bin:/bin",
                "XDG_RUNTIME_DIR": str(self.runtime), "XDG_CONFIG_HOME": str(self.root / "cfg"), "LANG": "C.UTF-8"}

    def served_pid(self, exe: Path, env: dict[str, str], name: str = "smoke-app") -> int:
        """Wait until the fake claude runs for the project; return its pid."""
        def check():
            status = subprocess.run([exe, "--config", self.config, "status", "--json"], env=env,
                                    capture_output=True, text=True)
            if status.returncode != 0 or not self.log.exists():
                return None
            projects = json.loads(status.stdout)["projects"]
            running = [p for p in projects if p["name"] == name and p["status"] == "running" and p.get("pid")]
            return running[0]["pid"] if running else None
        pid = wait_for(f"{name} to be served", check)
        log = self.log.read_text()
        if "remote-control" not in log:
            fail(f"the fake claude was not started as a Remote Control server:\n{log}")
        if "LD_LIBRARY_PATH=<unset>" not in log:
            fail(f"the bundled libraries leaked into the server's environment:\n{log}")
        print(f"ok {name} served by pid {pid}")
        return pid


def run(cmd: list, **kwargs) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        fail(f"{' '.join(map(str, cmd))} exited with {result.returncode}:\n{result.stdout}{result.stderr}")
    return result


def basics(exe: Path, version: str, root: Path) -> None:
    out = run([exe, "--version"]).stdout.strip()
    if out != f"rc-shepherd {version}":
        fail(f"--version printed {out!r}, expected 'rc-shepherd {version}'")
    print(f"ok {out}")
    run([exe, "--help"])
    run([exe, "completion", "bash"])
    example = root / "example" / "config.toml"
    env = {"HOME": str(root), "PATH": "/usr/bin:/bin"}
    run([exe, "--config", example, "config", "init"], env=env)
    run([exe, "--config", example, "config", "check"], env=env)
    print("ok help, completion, config init and config check")


def foreground(exe: Path, root: Path) -> None:
    box = Sandbox(root)
    env = box.env()
    supervisor = subprocess.Popen([exe, "--config", box.config, "run"], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        pid = box.served_pid(exe, env)
    finally:
        supervisor.send_signal(signal.SIGTERM)
        try:
            output, _ = supervisor.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            supervisor.kill()
            fail("the supervisor did not stop within 30 s of SIGTERM")
    if supervisor.returncode != 0:
        fail(f"the supervisor exited with {supervisor.returncode}:\n{output}")
    wait_for("the server to stop", lambda: not alive(pid), timeout=10)
    print("ok foreground run: SIGTERM stopped the server and the supervisor")


def systemd(exe: Path, root: Path) -> None:
    box = Sandbox(root)
    env = box.env()
    unit = f"rc-shepherd-smoke-{os.getpid()}.service"
    setenv = [f"--setenv={k}={v}" for k, v in env.items() if k != "USER"]
    run(["systemd-run", "--user", f"--unit={unit}", "--property=KillMode=mixed", *setenv,
         "--", exe, "--config", box.config, "run"])
    try:
        pid = box.served_pid(exe, env)
        if run(["systemctl", "--user", "is-active", unit]).stdout.strip() != "active":
            fail(f"{unit} is not active")
        # What the service's ExecReload does: SIGHUP to the main process, which is the one-file
        # bootloader here; it must pass the signal on, and the supervisor then reloads.
        main = int(run(["systemctl", "--user", "show", unit, "-p", "MainPID", "--value"]).stdout)
        box.add_project("smoke-two")
        os.kill(main, signal.SIGHUP)
        second = box.served_pid(exe, env, "smoke-two")
        if not alive(pid):
            fail("reloading the configuration stopped the first server")
        print("ok SIGHUP to the unit's main process reloaded the configuration")
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], check=False)
    result = subprocess.run(["systemctl", "--user", "show", unit, "-p", "Result", "--value"],
                            capture_output=True, text=True).stdout.strip()
    subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True, check=False)
    if result not in ("", "success"):
        journal = subprocess.run(["journalctl", "--user", "-u", unit, "--no-pager"], capture_output=True, text=True)
        fail(f"{unit} ended with result {result}:\n{journal.stdout}")
    wait_for("the servers to stop", lambda: not alive(pid) and not alive(second), timeout=10)
    print(f"ok systemd user unit {unit}: served the projects and stopped cleanly")


def service(exe: Path, root: Path) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        fail("--service changes this user's real service and ~/.claude.json: CI machines only")
    box = Sandbox(root, home=Path.home())
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    try:
        print(run([exe, "--config", box.config, "service", "install", "--path", "/usr/bin:/bin"], env=env).stdout)
        unit = (Path.home() / ".config" / "systemd" / "user" / "rc-shepherd.service").read_text()
        if f'ExecStart="{exe}" "--config" "{box.config}" "run"' not in unit:
            fail(f"unexpected unit:\n{unit}")
        pid = box.served_pid(exe, env)
        doctor = subprocess.run([exe, "--config", box.config, "doctor"], env=env, capture_output=True, text=True)
        print(doctor.stdout)
        if "lets Python import" in doctor.stdout:
            fail("doctor treats the standalone unit as a Python one")
    finally:
        print(run([exe, "--config", box.config, "service", "uninstall"], env=env).stdout)
    wait_for("the server to stop", lambda: not alive(pid), timeout=10)
    print("ok service install: rc-shepherd.service ran the executable; uninstall stopped it")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--systemd", action="store_true")
    parser.add_argument("--service", action="store_true")
    args = parser.parse_args()
    exe = args.executable.resolve()
    with tempfile.TemporaryDirectory(prefix="rc-shepherd-smoke-") as tmp:
        root = Path(tmp)
        for name, step, wanted in [("basics", lambda r: basics(exe, args.version, r), True),
                                   ("foreground", lambda r: foreground(exe, r), True),
                                   ("systemd", lambda r: systemd(exe, r), args.systemd),
                                   ("service", lambda r: service(exe, r), args.service)]:
            if wanted:
                (root / name).mkdir()
                step(root / name)
    print("standalone smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
