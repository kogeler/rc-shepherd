#!/usr/bin/env python3
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Install rouseabout in one command: the standalone executable of a release, the hub's login, the service.

    curl -fsSL https://raw.githubusercontent.com/kogeler/rouseabout/main/install.py | python3 -
    curl -fsSL https://raw.githubusercontent.com/kogeler/rouseabout/main/install.py | python3 - --version 0.13.0

It downloads the executable of the latest release (or of --version) and checks it against the
release's SHA256SUMS.txt, installs it as ~/.local/bin/rouseabout with its bash completion, runs
`rouseabout login` in your terminal (the hub needs its own Claude login before the service can run
it), then installs the systemd user service. Run it again at any time: it only does what is
missing, and restarts the service only when its executable or its unit changed. It writes under
your home folder only and never uses sudo.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RELEASES = "https://github.com/kogeler/rouseabout/releases"
UNIT_NAME = "rouseabout.service"
SUMS = "SHA256SUMS.txt"
MIN_PYTHON = (3, 11)
MIN_GLIBC = (2, 39)  # what the standalone executables are built against
ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
# X.Y.Z, or the candidate of a pull request (X.Y.Z-prN.gSHA7).
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.]+)?")
MAX_SUMS = 1 << 16
MAX_BINARY = 256 << 20
LOOPBACK = ("127.0.0.1", "::1", "localhost")
CLAUDE_INSTALL = "curl -fsSL https://claude.ai/install.sh | bash"
# Where tools that manage their own installation put rouseabout: theirs to upgrade or remove.
MANAGED = (("uv", "/uv/tools/"), ("pipx", "/pipx/"))


class InstallError(Exception):
    pass


def say(text: str = "") -> None:
    print(text, flush=True)


# -- where things go ----------------------------------------------------------------------
class Paths:
    def __init__(self, env: dict[str, str], bin_dir: str | None = None):
        home = Path(env["HOME"])
        data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        self.home = home
        self.binary = Path(bin_dir).expanduser() / "rouseabout" if bin_dir else home / ".local" / "bin" / "rouseabout"
        self.completion = data / "bash-completion" / "completions" / "rouseabout"
        self.record = data / "rouseabout" / "installer.json"  # what this installer put in place
        self.legacy_venv = data / "rouseabout" / "venv"  # install.sh's, before this installer
        self.unit = config / "systemd" / "user" / UNIT_NAME
        self.config = config / "rouseabout"
        self.state = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state") / "rouseabout"
        runtime = env.get("XDG_RUNTIME_DIR")
        self.runtime = Path(runtime) / "rouseabout" if runtime else Path(f"/tmp/rouseabout-{os.getuid()}")


# -- downloads ----------------------------------------------------------------------------
def check_url(url: str) -> None:
    """HTTPS only, but for a server on this machine (the tests' releases)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
        raise InstallError(f"refusing to download from {url}: HTTPS only")


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows redirects to HTTPS only; with follow=False, does not follow them at all."""

    def __init__(self, follow: bool):
        self.follow = follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.follow:
            return None  # urlopen then raises an HTTPError that carries the Location
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, follow: bool = True, method: str = "GET"):
    check_url(url)
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "rouseabout-installer"})
    return urllib.request.build_opener(_Redirects(follow)).open(request, timeout=60)


def fetch(url: str, limit: int, sink=None) -> bytes | str:
    """The body of `url` (at most `limit` bytes); with `sink` (a binary file), written there and its
    SHA-256 returned instead."""
    digest, size, kept = hashlib.sha256(), 0, []
    try:
        with _open(url) as response:
            while chunk := response.read(1 << 16):
                size += len(chunk)
                if size > limit:
                    raise InstallError(f"{url} is larger than expected ({limit} bytes at most)")
                digest.update(chunk)
                if sink is None:
                    kept.append(chunk)
                else:
                    sink.write(chunk)
    except urllib.error.HTTPError as exc:
        raise InstallError(f"cannot download {url}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError(f"cannot download {url}: {getattr(exc, 'reason', exc)}") from None
    return b"".join(kept) if sink is None else digest.hexdigest()


def latest_version(releases: str) -> str:
    """The version of the latest release: where GitHub's /releases/latest redirects (prereleases,
    such as pull request candidates, are never the latest)."""
    url = f"{releases}/latest"
    try:
        with _open(url, follow=False, method="HEAD"):
            pass
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location", "") if exc.code in (301, 302, 303, 307, 308) else None
        if location is None:
            raise InstallError(f"cannot find the latest release ({url}): HTTP {exc.code}") from None
        match = re.search(r"/tag/v([^/?#]+)$", urllib.parse.urlsplit(location).path)
        if match and VERSION.fullmatch(match.group(1)):
            return match.group(1)
        raise InstallError(f"cannot find the latest release: {url} leads to {location}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError(f"cannot find the latest release ({url}): {getattr(exc, 'reason', exc)}") from None
    raise InstallError(f"no release is published yet ({releases})")


def release_sums(releases: str, version: str) -> dict[str, str]:
    url = f"{releases}/download/v{version}/{SUMS}"
    try:
        text = fetch(url, MAX_SUMS).decode("utf-8", "replace")
    except InstallError as exc:
        if "HTTP 404" in str(exc):
            raise InstallError(f"no release {version} with executables: see {releases}") from None
        raise
    sums = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *]?(\S+)", line.strip())
        if match:
            sums[match.group(2)] = match.group(1)
    return sums


def sha256_of(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(1 << 16):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


# -- this machine --------------------------------------------------------------------------
def check_platform(system: str = sys.platform, machine: str | None = None, libc: str | None = "") -> str:
    """The architecture of the executable to install; InstallError when none fits this machine."""
    if system != "linux":
        raise InstallError("rouseabout runs on Linux only (systemd user services and /proc)")
    machine = machine or platform.machine()
    arch = ARCHES.get(machine.lower())
    if arch is None:
        raise InstallError(f"no executable for {machine}: install the package instead (uv tool install rouseabout)")
    if libc == "":
        try:
            libc = os.confstr("CS_GNU_LIBC_VERSION")
        except (ValueError, OSError):
            libc = None
    match = re.fullmatch(r"glibc (\d+)\.(\d+).*", libc or "")
    if not match or (int(match.group(1)), int(match.group(2))) < MIN_GLIBC:
        found = libc or "not glibc"
        raise InstallError(f"the executables need glibc {'.'.join(map(str, MIN_GLIBC))} or newer ({found} here): "
                           "install the package instead (uv tool install rouseabout)")
    return arch


def find_claude(env: dict[str, str], home: Path) -> str | None:
    """Claude Code, where rouseabout looks for it: PATH, then where its installers put it."""
    found = shutil.which("claude", path=env.get("PATH"))
    if found:
        return found
    for candidate in (home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude"):
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def run_version(binary: Path) -> str | None:
    """`binary --version` as "rouseabout X.Y.Z" says it: X.Y.Z, or None."""
    try:
        done = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.fullmatch(r"rouseabout (\S+)", done.stdout.strip())
    return match.group(1) if done.returncode == 0 and match else None


def read_record(paths: Paths) -> dict:
    try:
        data = json.loads(paths.record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def classify(paths: Paths) -> tuple[str, str]:
    """What is at the executable's place: ("none" | "ours" | "legacy" | "managed" | "foreign", detail)."""
    target = paths.binary
    if target.is_symlink():
        link = os.readlink(target)
        resolved = str(target.parent / link)
        if resolved.startswith(str(paths.legacy_venv) + os.sep):
            return "legacy", resolved  # install.sh's virtual environment: replaced by the executable
        for tool, marker in MANAGED:
            if marker in resolved:
                return "managed", tool
        return "foreign", f"a link to {link}"
    if not target.exists():
        return "none", ""
    if not target.is_file():
        return "foreign", "not a file"
    record = read_record(paths)
    if record.get("sha256") and record.get("sha256") == sha256_of(target):
        return "ours", str(record.get("version", ""))
    version = run_version(target)  # an executable put there by hand, as the documentation showed
    return ("ours", version) if version else ("foreign", "not rouseabout")


# -- the terminal ----------------------------------------------------------------------------
def open_tty(env: dict[str, str]):
    """The terminal the installer runs in, even when stdin is the script itself (curl | python3 -);
    None without one."""
    try:
        return open(env.get("ROUSEABOUT_TTY") or "/dev/tty", "r+b", buffering=0)
    except OSError:
        return None


def ask(tty, question: str, default: bool) -> bool:
    """A yes/no question on the terminal; the default without one."""
    if tty is None:
        return default
    tty.write(f"{question} {'[Y/n]' if default else '[y/N]'} ".encode())
    answer = tty.readline().decode(errors="replace").strip().lower()
    return default if not answer else answer in ("y", "yes")


# -- steps ---------------------------------------------------------------------------------
def install_binary(paths: Paths, releases: str, version: str, arch: str, sums: dict[str, str]) -> bool:
    """Put the release's executable in place, checked; False when it is there already."""
    asset = f"rouseabout-linux-{arch}"
    expected = sums.get(asset)
    if expected is None:
        raise InstallError(f"release {version} has no {asset} in its {SUMS}")
    if sha256_of(paths.binary) == expected and not paths.binary.is_symlink():
        say(f"rouseabout {version} is already installed: {paths.binary}")
        return False
    paths.binary.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".rouseabout-", dir=paths.binary.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as sink:
            got = fetch(f"{releases}/download/v{version}/{asset}", MAX_BINARY, sink)
        if got != expected:
            raise InstallError(f"{asset} of release {version} does not match its {SUMS} (got {got}, expected "
                               f"{expected}): nothing was changed")
        temporary.chmod(0o755)
        reported = run_version(temporary)
        if reported != version:
            raise InstallError(f"{asset} of release {version} reports version {reported}: nothing was changed")
        if paths.binary.is_symlink():
            paths.binary.unlink()
        os.replace(temporary, paths.binary)  # atomic: a running service keeps the file it started from
    finally:
        temporary.unlink(missing_ok=True)
    say(f"installed rouseabout {version}: {paths.binary}")
    return True


def write_record(paths: Paths, version: str) -> None:
    paths.record.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": version, "sha256": sha256_of(paths.binary), "path": str(paths.binary)}
    paths.record.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def install_completion(paths: Paths) -> None:
    done = subprocess.run([str(paths.binary), "completion", "bash"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        say(f"warning: no bash completion: {done.stderr.strip()}")
        return
    with contextlib.suppress(OSError):
        if paths.completion.read_text(encoding="utf-8") == done.stdout:
            return
    paths.completion.parent.mkdir(parents=True, exist_ok=True)
    paths.completion.write_text(done.stdout, encoding="utf-8")
    say(f"bash completion: {paths.completion}")


def login(paths: Paths, env: dict[str, str], tty) -> None:
    """The hub needs its own Claude login before the service can run it: `rouseabout login` in the
    terminal (it does only what is missing). Without one, `rouseabout login --check` must pass."""
    binary = str(paths.binary)
    if tty is not None:
        say("\nLogging the hub in to Claude (rouseabout login): it only does what is missing")
        done = subprocess.run([binary, "login"], stdin=tty, stdout=tty, stderr=tty, env=env)
        if done.returncode != 0:
            raise InstallError("rouseabout login did not finish: the service was not installed or restarted. "
                               "Run this installer again (or rouseabout login) to go on")
        return
    check = subprocess.run([binary, "login", "--check"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL)
    if check.returncode == 0:
        say("the hub and you are logged in to Claude (rouseabout login --check)")
        return
    details = "\n".join(f"  {line}" for line in check.stdout.splitlines() if line.startswith("missing"))
    raise InstallError("no terminal to log in with, and the hub cannot run without its Claude login:"
                       + (f"\n{details}\n" if details else " ")
                       + "Run this installer in a terminal, or add --no-login and run `rouseabout login` later")


def _systemctl(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=capture, text=True,
                          stdin=subprocess.DEVNULL)


def service_state() -> tuple[str, str]:
    """(ActiveState, MainPID) of the unit."""
    done = _systemctl("show", UNIT_NAME, "-p", "ActiveState", "-p", "MainPID")
    values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    return values.get("ActiveState", ""), values.get("MainPID", "0")


def working_projects(paths: Paths) -> list[str] | None:
    """The started projects whose sessions work now; None when it cannot be told."""
    done = subprocess.run([str(paths.binary), "status", "--json"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)
    try:
        projects = json.loads(done.stdout).get("projects") or []
    except (ValueError, AttributeError):
        return None
    return [str(p.get("label") or p.get("name")) for p in projects
            if isinstance(p, dict) and not p.get("hub") and p.get("pid") and p.get("idle_since") is None]


def inside_unit(cgroup_file: str = "/proc/self/cgroup") -> bool:
    """Whether this runs inside the service (a session it serves): a restart would stop it."""
    try:
        return f"/{UNIT_NAME}" in Path(cgroup_file).read_text(encoding="utf-8")
    except OSError:
        return False


def service(paths: Paths, env: dict[str, str], tty, changed: bool, assume_yes: bool) -> None:
    """Install the user service (`rouseabout service install --no-start`), then start it, or restart
    it when its executable or its unit changed: never while sessions work, unless confirmed."""
    if shutil.which("systemctl", path=env.get("PATH")) is None:
        raise InstallError("systemctl not found: rouseabout runs as a systemd user service (or add --no-service)")
    before = paths.unit.read_text(encoding="utf-8") if paths.unit.exists() else None
    say("")
    done = subprocess.run([str(paths.binary), "service", "install", "--no-start"], capture_output=True, text=True,
                          env=env, stdin=subprocess.DEVNULL)
    for line in (done.stdout + done.stderr).splitlines():
        say(line)
    if done.returncode != 0:
        raise InstallError("rouseabout service install failed (see above)")
    unit_changed = before != paths.unit.read_text(encoding="utf-8")
    state, _pid = service_state()
    if state != "active":
        if _systemctl("start", UNIT_NAME).returncode != 0:
            raise InstallError(f"the service did not start: see `journalctl --user -u {UNIT_NAME}`")
        say("service started")
        return
    if not (changed or unit_changed):
        say("the service runs this version already: left alone")
        return
    why = "the new executable" if changed else "its new unit"
    working = working_projects(paths)
    if not assume_yes and working != []:
        whose = ", ".join(working) if working else "some projects (unknown)"
        if not ask(tty, f"Sessions of {whose} are working: restart the service on {why} now, interrupting "
                        "them?", False):
            say(f"service not restarted: it still runs the previous one. Restart it when convenient: "
                f"systemctl --user restart {UNIT_NAME}")
            return
    if inside_unit(env.get("ROUSEABOUT_CGROUP") or "/proc/self/cgroup"):
        say(f"restarting the service on {why}: this session is served by it and will disconnect, then reattach")
        _systemctl("--no-block", "restart", UNIT_NAME)
        return
    if _systemctl("restart", UNIT_NAME).returncode != 0:
        raise InstallError(f"the service did not restart: see `journalctl --user -u {UNIT_NAME}`")
    say(f"service restarted on {why}")


def remove_legacy(paths: Paths) -> None:
    """install.sh's virtual environment, now that the executable replaced it."""
    if paths.legacy_venv.is_dir() and not paths.legacy_venv.is_symlink():
        shutil.rmtree(paths.legacy_venv)
        say(f"removed install.sh's virtual environment: {paths.legacy_venv}")


def install(args, env: dict[str, str], paths: Paths) -> int:
    arch = check_platform()
    kind, detail = classify(paths)
    if kind == "managed":
        raise InstallError(f"rouseabout is installed with {detail} ({paths.binary}): upgrade it with {detail}, or "
                           f"remove it first ({detail} uninstall rouseabout) to use this installer")
    if kind == "foreign":
        raise InstallError(f"{paths.binary} is in the way ({detail}): move it, then run this installer again")
    if not (args.no_login and args.no_service) and find_claude(env, paths.home) is None:
        raise InstallError(f"Claude Code (claude) is not installed. Install it first: {CLAUDE_INSTALL}")
    releases = (env.get("ROUSEABOUT_RELEASES") or RELEASES).rstrip("/")
    version = latest_version(releases) if args.version in (None, "latest") else args.version.lstrip("v")
    if not VERSION.fullmatch(version):
        raise InstallError(f"not a version: {args.version} (X.Y.Z, or latest)")
    say(f"rouseabout {version} for linux-{arch}, from {releases}")
    changed = install_binary(paths, releases, version, arch, release_sums(releases, version))
    write_record(paths, version)
    install_completion(paths)
    if str(paths.binary.parent) not in env.get("PATH", "").split(os.pathsep):
        say(f"warning: {paths.binary.parent} is not in your PATH: add it to your shell profile")
    tty = open_tty(env)
    try:
        if args.no_login:
            say("\nnot logging in (--no-login): the service cannot run the hub until `rouseabout login`")
        else:
            login(paths, env, tty)
        if args.no_service:
            if changed and paths.unit.exists():
                say(f"service left alone (--no-service): restart it to use {version}: "
                    f"systemctl --user restart {UNIT_NAME}")
        else:
            service(paths, env, tty, changed or kind == "legacy", args.yes)
    finally:
        if tty is not None:
            tty.close()
    if kind == "legacy":
        remove_legacy(paths)
    say("")
    subprocess.run([str(paths.binary), "doctor"], env=env, stdin=subprocess.DEVNULL)
    say("\nNext: trust your projects once each (rouseabout trust ~/path/to/project), then pick the hub in the "
        "Claude app")
    return 0


def uninstall(args, env: dict[str, str], paths: Paths) -> int:
    kind, detail = classify(paths)
    if kind == "managed":
        raise InstallError(f"rouseabout is installed with {detail}: run `rouseabout service uninstall`, then "
                           f"`{detail} uninstall rouseabout`")
    if kind == "foreign":
        raise InstallError(f"{paths.binary} is not rouseabout ({detail}): nothing removed")
    tty = open_tty(env)
    try:
        if args.purge and not args.yes and not ask(
                tty, "Also remove the configuration, the state, and the hub's folder and Claude login?", False):
            raise InstallError("cancelled (add --yes to confirm without a terminal)")
    finally:
        if tty is not None:
            tty.close()
    binary = paths.binary if kind in ("ours", "legacy") else None
    if binary is not None:
        command = [str(binary), "service", "uninstall", *(["--purge", "--yes"] if args.purge else [])]
        if subprocess.run(command, env=env, stdin=subprocess.DEVNULL).returncode != 0:
            raise InstallError("rouseabout service uninstall failed (see above): nothing else was removed")
    else:
        if paths.unit.exists():
            _systemctl("disable", "--now", UNIT_NAME)
            paths.unit.unlink()
            _systemctl("daemon-reload")
            say(f"removed {paths.unit}")
        if args.purge:
            for folder in (paths.config, paths.runtime, paths.state):
                if folder.exists():
                    for root, dirs, _files in os.walk(folder):  # the hub's folder is read-only
                        for name in dirs:
                            with contextlib.suppress(OSError):
                                (Path(root) / name).chmod(0o700)
                    folder.chmod(0o700)
                    shutil.rmtree(folder)
                    say(f"removed {folder}")
    for path in (paths.binary if binary is not None else None, paths.completion, paths.record):
        if path is not None and (path.exists() or path.is_symlink()):
            path.unlink()
            say(f"removed {path}")
    remove_legacy(paths)
    with contextlib.suppress(OSError):
        paths.record.parent.rmdir()  # only when nothing else is left there
    say("rouseabout uninstalled" + ("" if args.purge else
                                    f" (kept: {paths.config}, and the hub's login in {paths.state})"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="install.py", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", help="the release to install: X.Y.Z, or latest (default)")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="restart the service even while sessions work; confirm --purge")
    parser.add_argument("--no-login", action="store_true",
                        help="do not run rouseabout login (the service cannot run the hub until you do)")
    parser.add_argument("--no-service", action="store_true", help="do not install, start or restart the service")
    parser.add_argument("--bin-dir", help="where to install the executable (default: ~/.local/bin)")
    parser.add_argument("--uninstall", action="store_true",
                        help="remove the service, the executable and its completion")
    parser.add_argument("--purge", action="store_true",
                        help="with --uninstall: also the configuration, the state and the hub's folder and login")
    return parser


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    env = dict(os.environ if env is None else env)
    args = build_parser().parse_args(argv)
    if sys.version_info < MIN_PYTHON:
        print(f"error: the installer needs Python {'.'.join(map(str, MIN_PYTHON))} or newer", file=sys.stderr)
        return 1
    if args.purge and not args.uninstall:
        print("error: --purge goes with --uninstall", file=sys.stderr)
        return 2
    if not env.get("HOME"):
        print("error: HOME is not set", file=sys.stderr)
        return 1
    paths = Paths(env, args.bin_dir)
    try:
        return uninstall(args, env, paths) if args.uninstall else install(args, env, paths)
    except InstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ncancelled", file=sys.stderr)
        return 130


# Everything runs from here, on the last line: a truncated download never gets that far.
if __name__ == "__main__":
    sys.exit(main())
