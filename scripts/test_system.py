#!/usr/bin/env python3
# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""The podman harness: everything that starts real processes runs here, never on your machine.

Each suite runs in a fresh throwaway container per distribution, with systemd as PID 1 and a user
whose systemd user manager runs (as on a real machine), without network:

  pytest      the whole test suite, with the tests that start the fake claude as real processes
              (servers, sessions, PIDs, signals, process tracking: ROUSEABOUT_SYSTEM_TESTS=1), and
              the 100% coverage gate;
  standalone  scripts/smoke_standalone.py --systemd --service on the executable (--binary): the real
              user service of that container's user;
  installer   tests/system/installer_scenario.py: install.py end to end, the README's command,
              against the executable (--binary) as the latest release and a pinned older release
              (downloaded once from GitHub into .cache/, checked against its SHA-256).

    test_system.py [--distro D]... [--suite S]... [--binary dist/rouseabout-linux-ARCH]
                   [--container "podman"] [--keep]
    test_system.py --build dist [--container "podman"]

--build builds the standalone executable of this machine's architecture in a container: Python
3.14 on Debian 12 (glibc 2.36), older than every supported system, as CI builds them on Ubuntu
24.04. One built against this machine's glibc may not run on the others (a newer glibc's symbols).

The images (localhost/rouseabout-system-test:<distro>) are built from tests/system/Containerfile
on pinned base images, with the test tools of requirements/dev.txt; the network is needed to
build them, not to run the suites.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
IMAGE = "localhost/rouseabout-system-test"
DISTROS = {  # pinned multi-architecture indexes (amd64, arm64): a base image changes only with this file
    "ubuntu-26.04": "docker.io/library/ubuntu:26.04"
                    "@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd",
    "debian-13": "docker.io/library/debian:13"
                 "@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2",
}
SUITES = ("pytest", "standalone", "installer")
BUILD_IMAGE = "localhost/rouseabout-build:py3.14-bookworm"
BUILD_BASE = ("docker.io/library/python:3.14-slim-bookworm"
              "@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7")
# The older release the installer scenario downgrades to and upgrades from.
OLD_RELEASE = "0.12.0"
OLD_SHA256 = {"amd64": "b774879531b017eff6c7eb84fea16f28f648fb9a98a38d7910fd0a176cb321b8",
              "arm64": "ec59e9edb9b699d0556c17d6e03a1e3ea8fd7eb79e6c78ba2e82ef8654a1e031"}
CACHE = REPO / ".cache" / "system-tests"
# Not copied into the containers: environments, builds, caches, history, local notes.
EXCLUDED = {".venv", "dist", "build", ".git", ".cache", "tmp", "coverage", "__pycache__", ".pytest_cache",
            ".ruff_cache"}
HOME = "/home/tester"


def say(text: str) -> None:
    print(text, flush=True)


class Harness:
    def __init__(self, container: list[str], keep: bool):
        self.container, self.keep = container, keep

    def podman(self, *args: str, check: bool = True, capture: bool = True, stdin: bytes | None = None,
               timeout: float = 3600) -> subprocess.CompletedProcess:
        done = subprocess.run([*self.container, *args], input=stdin, capture_output=capture, timeout=timeout)
        if check and done.returncode != 0:
            detail = (done.stdout or b"").decode(errors="replace") + (done.stderr or b"").decode(errors="replace")
            raise SystemExit(f"FAIL: {' '.join(self.container)} {' '.join(args[:3])} ...: {detail.strip()[-2000:]}")
        return done

    def image(self, tag: str, containerfile: str, requirements: str, base: str) -> str:
        """Build (or reuse, from podman's layer cache) an image; an image of ours that a rebuild
        replaced is removed, by its id (the image store may be shared)."""
        old = self.podman("image", "inspect", "--format", "{{.Id}}", tag, check=False).stdout.decode().strip()
        with tempfile.TemporaryDirectory() as context:
            shutil.copy(REPO / "tests" / "system" / containerfile, Path(context) / "Containerfile")
            shutil.copy(REPO / "requirements" / requirements, Path(context) / requirements)
            say(f"building {tag} (on {base})")
            self.podman("build", "--quiet", "--build-arg", f"BASE={base}", "-t", tag, context)
        new = self.podman("image", "inspect", "--format", "{{.Id}}", tag).stdout.decode().strip()
        if old and old != new:
            self.podman("rmi", old, check=False)
        return tag

    def distro_image(self, distro: str) -> str:
        return self.image(f"{IMAGE}:{distro}", "Containerfile", "dev.txt", DISTROS[distro])

    def build(self, output: Path) -> Path:
        """The standalone executable, built in a container (see --build)."""
        image = self.image(BUILD_IMAGE, "Containerfile.build", "standalone.txt", BUILD_BASE)
        name = f"rouseabout-build-{os.getpid()}"
        self.podman("run", "-d", "--name", name, "--network=none", image, "sleep", "infinity")
        try:
            self.copy_in(name, {".": REPO}, "/build", user="root")
            variables = ["--env", f"ROUSEABOUT_BUILD_VERSION={os.environ['ROUSEABOUT_BUILD_VERSION']}"] \
                if os.environ.get("ROUSEABOUT_BUILD_VERSION") else []
            built = self.podman("exec", "--workdir", "/build", *variables, name, "/opt/build/bin/python", "-I",
                                "scripts/build_standalone.py", check=False, capture=False)
            if built.returncode != 0:
                raise SystemExit("FAIL: the build failed (see above)")
            listed = self.podman("exec", name, "sh", "-c", "ls /build/dist/rouseabout-linux-*").stdout.decode()
            artifact = listed.split()[0]
            output.mkdir(parents=True, exist_ok=True)
            self.podman("cp", f"{name}:{artifact}", str(output))
        finally:
            self.podman("rm", "-f", name, check=False)
        target = output / Path(artifact).name
        say(f"built {target}: {binary_version(target)}")
        return target

    def start(self, image: str, name: str) -> str:
        """A container with systemd up and the test user's manager running; its uid."""
        self.podman("run", "-d", "--name", name, "--systemd=always", "--network=none", image)
        deadline = time.monotonic() + 180
        while True:  # systemd may not take connections yet right after the start
            state = self.podman("exec", name, "systemctl", "is-system-running", "--wait", check=False, timeout=180)
            said = (state.stdout + state.stderr).decode(errors="replace").strip()
            if state.stdout.decode().strip() in ("running", "degraded"):
                break
            if time.monotonic() > deadline:
                status = self.podman("inspect", "--format", "{{.State.Status}} (exit code {{.State.ExitCode}})",
                                     name, check=False).stdout.decode().strip()
                logs = self.podman("logs", "--tail", "60", name, check=False)
                raise SystemExit(f"FAIL: systemd did not come up in {name}: {said or 'no answer'}\n"
                                 f"container: {status}\n{(logs.stdout + logs.stderr).decode(errors='replace')}")
            time.sleep(1)
        uid = self.podman("exec", name, "id", "-u", "tester").stdout.decode().strip()
        self.podman("exec", name, "loginctl", "enable-linger", "tester")
        deadline = time.monotonic() + 60
        while self.podman("exec", name, "systemctl", "is-active", f"user@{uid}.service",
                          check=False).stdout.decode().strip() != "active":
            if time.monotonic() > deadline:
                raise SystemExit(f"FAIL: the user manager of tester did not start in {name}")
            time.sleep(0.5)
        return uid

    def copy_in(self, name: str, files: dict[str, Path], folder: str, user: str = "tester") -> None:
        """Copy files and folders into the container, into the tester's home unless `folder` is
        absolute (as `user`: a mount would keep the host's owner and modes, which tester could not
        read)."""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for arcname, source in files.items():
                tar.add(source, arcname=arcname,
                        filter=lambda info: None if Path(info.name).name in EXCLUDED else info)
        target = folder if folder.startswith("/") else f"{HOME}/{folder}"
        self.podman("exec", "--user", user, name, "mkdir", "-p", target)
        self.podman("exec", "-i", "--user", user, name, "tar", "-C", target, "-xf", "-", stdin=buffer.getvalue())

    def run_as_tester(self, name: str, uid: str, command: str, env: dict[str, str] | None = None) -> int:
        variables = {"HOME": HOME, "XDG_RUNTIME_DIR": f"/run/user/{uid}", "LANG": "C.UTF-8", **(env or {})}
        args = ["exec", "--user", "tester", "--workdir", f"{HOME}/work"]
        for key, value in variables.items():
            args += ["--env", f"{key}={value}"]
        return self.podman(*args, name, "bash", "-c", command, check=False, capture=False).returncode

    def diagnose(self, name: str, uid: str) -> None:
        say("--- the user's journal (last lines)")
        self.run_as_tester(name, uid, "journalctl --user --no-pager -n 120 || true")

    def stop(self, name: str) -> None:
        if self.keep:
            say(f"kept: {name} (remove it with: {' '.join(self.container)} rm -f {name})")
        else:
            self.podman("rm", "-f", name, check=False)


def binary_version(binary: Path) -> str:
    done = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True)
    return done.stdout.split()[-1]


def old_release(arch: str) -> Path:
    """The pinned older release's executable, downloaded once and checked."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"rouseabout-{OLD_RELEASE}-linux-{arch}"
    if not path.exists():
        url = f"https://github.com/kogeler/rouseabout/releases/download/v{OLD_RELEASE}/rouseabout-linux-{arch}"
        say(f"downloading {url}")
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read()
        partial = path.with_suffix(".part")
        partial.write_bytes(data)
        partial.replace(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != OLD_SHA256[arch]:
        path.unlink()
        raise SystemExit(f"FAIL: {path.name} does not match its pinned SHA-256: removed, try again")
    return path


def releases(root: Path, binary: Path, version: str, arch: str) -> Path:
    """The releases as GitHub serves them: this executable as the latest, the older one, and one
    whose SHA256SUMS.txt does not match its executable."""
    asset = f"rouseabout-linux-{arch}"
    for name, source, digest in ((version, binary, None), (OLD_RELEASE, old_release(arch), None),
                                 ("0.0.1", binary, "0" * 64)):
        folder = root / "releases" / "download" / f"v{name}"
        folder.mkdir(parents=True)
        shutil.copy(source, folder / asset)
        (folder / asset).chmod(0o755)
        digest = digest or hashlib.sha256((folder / asset).read_bytes()).hexdigest()
        (folder / "SHA256SUMS.txt").write_text(f"{digest}  {asset}\n")
    shutil.copy(REPO / "install.py", root / "install.py")
    return root


def suite_command(suite: str, version: str) -> tuple[str, dict[str, str]]:
    if suite == "pytest":
        return ("/opt/venv/bin/pip install --quiet --disable-pip-version-check --no-deps --no-build-isolation -e . "
                "&& /opt/venv/bin/coverage run -m pytest -q -p no:cacheprovider && /opt/venv/bin/coverage report",
                {"ROUSEABOUT_SYSTEM_TESTS": "1", "PYTHONSAFEPATH": "1", "COVERAGE_FILE": f"{HOME}/.coverage"})
    if suite == "standalone":
        return (f"python3 -I scripts/smoke_standalone.py {HOME}/srv/rouseabout --version {shlex.quote(version)} "
                "--systemd --service", {"ROUSEABOUT_THROWAWAY_MACHINE": "1"})
    return (f"python3 -I tests/system/installer_scenario.py --releases {HOME}/srv --latest {shlex.quote(version)} "
            f"--old {OLD_RELEASE} --fake-claude tests/system/fake_claude.py", {})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--distro", action="append", choices=sorted(DISTROS))
    parser.add_argument("--suite", action="append", choices=SUITES)
    parser.add_argument("--binary", type=Path, help="the standalone executable (standalone and installer suites)")
    parser.add_argument("--container", default=os.environ.get("CONTAINER") or "podman",
                        help='the container command (default: podman; CI: "sudo podman")')
    parser.add_argument("--keep", action="store_true", help="keep the containers, to look inside")
    parser.add_argument("--build", type=Path, metavar="DIR", help="only build the standalone executable into DIR")
    args = parser.parse_args(argv)
    distros, suites = args.distro or sorted(DISTROS), args.suite or list(SUITES)
    harness = Harness(shlex.split(args.container), args.keep)
    if args.build:
        harness.build(args.build)
        return 0
    version = arch = ""
    if set(suites) & {"standalone", "installer"}:
        if args.binary is None or not args.binary.is_file():
            parser.error("the standalone and installer suites need --binary (make standalone builds it)")
        version = binary_version(args.binary)
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    results = []
    with tempfile.TemporaryDirectory() as scratch:
        tree = releases(Path(scratch) / "srv", args.binary, version, arch) if "installer" in suites else None
        for distro in distros:
            image = harness.distro_image(distro)
            for suite in suites:
                name = f"rouseabout-{suite}-{distro}-{os.getpid()}"
                say(f"\n===== {suite} on {distro} ({name})")
                started = time.monotonic()
                uid = harness.start(image, name)
                try:
                    harness.copy_in(name, {".": REPO}, "work")
                    if suite == "standalone":
                        harness.copy_in(name, {"rouseabout": args.binary}, "srv")
                    if tree is not None and suite == "installer":
                        harness.copy_in(name, {".": tree}, "srv")
                    command, env = suite_command(suite, version)
                    code = harness.run_as_tester(name, uid, command, env)
                    if code != 0 and suite != "pytest":
                        harness.diagnose(name, uid)
                finally:
                    harness.stop(name)
                results.append((suite, distro, code, time.monotonic() - started))
    say("\n===== results")
    for suite, distro, code, seconds in results:
        say(f"{'ok  ' if code == 0 else 'FAIL'} {suite:<10} {distro:<13} {seconds:5.0f}s")
    return 0 if all(code == 0 for *_, code, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
