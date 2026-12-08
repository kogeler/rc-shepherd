"""Configuration: schema, validation, defaults and per-project merging."""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field, fields, replace
from importlib import resources
from pathlib import Path
from typing import Any

from rc_shepherd.units import parse_duration, parse_size

PERMISSION_MODES = ("default", "acceptEdits", "auto", "dontAsk", "plan", "bypassPermissions")
# The only flags extra_args may hold without allow_bypass = true (from `claude remote-control --help`): none of
# them changes permissions or what sessions load. Others, such as --permission-mode or --settings (whose file
# can set the mode too), would skip the checks made on the matching keys; an allow-list also covers new flags.
SAFE_EXTRA_FLAGS = ("--verbose", "-v", "--debug", "-d", "--debug-file", "--remote-control-session-name-prefix",
                    "--create-session-in-dir", "--no-create-session-in-dir")
SPAWN_MODES = ("same-dir", "worktree")
CHROME_MODES = ("", "on", "off")
DISCOVERY_MODES = ("auto", "list")
LOG_FORMATS = ("text", "json")
UPDATE_MODES = ("idle", "off")
TEMPLATE_FIELDS = {"name": "demo", "parent": "projects", "host": "localhost"}
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HIDDEN = "<hidden>"  # what JSON output and the state file show instead of env values


class ConfigError(ValueError):
    """The configuration file is invalid."""


class UnsafeStateDir(OSError):
    """The state folder could be controlled by another user."""


@dataclass(frozen=True)
class ServerOptions:
    """Options of one `claude remote-control` server."""

    permission_mode: str = ""
    spawn: str = "same-dir"
    capacity: int = 32
    settings: str = ""
    chrome: str = ""
    name_template: str = "{name}"
    extra_args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    allow_bypass: bool = False

    def as_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["extra_args"] = list(self.extra_args)
        # env values may be secrets: `config show`, `list --json`, `status --json` and state.json get the names only.
        data["env"] = {name: HIDDEN for name, _ in self.env}
        return data


@dataclass
class ProjectEntry:
    path: Path
    enabled: bool = True
    overrides: dict[str, Any] = field(default_factory=dict)


@dataclass
class Discovery:
    mode: str = "auto"
    roots: list[Path] = field(default_factory=list)
    depth: int = 0  # 0 = any depth
    require_trust: bool = True
    require_history: bool = True
    active_within: float | None = None
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    interval: float = 60.0
    max_servers: int = 0


@dataclass
class SupervisorOptions:
    backoff_base: float = 5.0
    backoff_max: float = 300.0
    healthy_after: float = 600.0
    stop_timeout: float = 10.0
    min_free_memory: int = 0
    on_failure: str = ""
    on_failure_after: int = 3
    claude_bin: str = "claude"
    log_format: str = "text"
    restart_on_update: str = "idle"
    idle_after: float = 1800.0


@dataclass
class Paths:
    home: Path
    config_file: Path
    claude_json: Path
    transcripts_root: Path
    state_file: Path


@dataclass
class Config:
    paths: Paths
    discovery: Discovery
    defaults: ServerOptions
    projects: list[ProjectEntry]
    supervisor: SupervisorOptions

    def entry_for(self, path: Path) -> ProjectEntry | None:
        for entry in self.projects:
            if entry.path == path:
                return entry
        return None

    def options_for(self, path: Path) -> ServerOptions:
        entry = self.entry_for(path)
        return replace(self.defaults, **entry.overrides) if entry else self.defaults

    def as_dict(self) -> dict[str, Any]:
        d = self.discovery
        s = self.supervisor
        return {
            "config_file": str(self.paths.config_file),
            "discovery": {
                "mode": d.mode, "roots": [str(r) for r in d.roots], "depth": d.depth,
                "require_trust": d.require_trust, "require_history": d.require_history,
                "active_within": d.active_within, "allow": d.allow, "deny": d.deny,
                "interval": d.interval, "max_servers": d.max_servers,
            },
            "defaults": self.defaults.as_dict(),
            "projects": [
                {"path": str(e.path), "enabled": e.enabled, **self.options_for(e.path).as_dict()}
                for e in self.projects
            ],
            "supervisor": {f.name: getattr(s, f.name) for f in fields(s)},
        }


# -- paths -------------------------------------------------------------------
def default_config_path(env: dict[str, str]) -> Path:
    base = env.get("XDG_CONFIG_HOME") or str(Path(env["HOME"]) / ".config")
    return Path(base) / "rc-shepherd" / "config.toml"


def default_state_file(env: dict[str, str]) -> Path:
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "rc-shepherd" / "state.json"
    # One level only under /tmp: a parent folder owned by someone else could swap ours.
    return Path(f"/tmp/rc-shepherd-{os.getuid()}") / "state.json"


def private_dir(folder: Path, create: bool = False) -> bool:
    """True when `folder` exists as a real folder owned by this user, closed to others.

    The state folder holds the supervisor pid and its request queue: a folder another
    user controls could redirect writes through symlinks or make the CLI signal any pid.
    """
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise UnsafeStateDir(f"{folder} is not a folder owned by you: refusing to use it")
    if info.st_mode & 0o077:
        os.chmod(folder, 0o700)
    return True


def expand(value: str, home: Path) -> Path:
    if value == "~" or value.startswith("~/"):
        return home / value[2:] if value != "~" else home
    path = Path(value)
    if not path.is_absolute():
        raise ConfigError(f"path {value!r} must be absolute or start with ~/")
    return path


def example_config() -> str:
    return resources.files("rc_shepherd").joinpath("config.example.toml").read_text(encoding="utf-8")


# -- validation helpers ------------------------------------------------------
class _Table:
    """Reads keys from a TOML table, reporting errors with their full path."""

    def __init__(self, data: Any, where: str):
        if not isinstance(data, dict):
            raise ConfigError(f"{where} must be a table")
        self.data = dict(data)
        self.where = where

    def err(self, key: str, message: str) -> ConfigError:
        return ConfigError(f"{self.where}.{key}: {message}")

    def get(self, key: str, check, default=None):
        if key not in self.data:
            return default
        value = self.data.pop(key)
        try:
            return check(value)
        except (ValueError, TypeError) as exc:
            raise self.err(key, str(exc)) from None

    def done(self) -> None:
        if self.data:
            raise ConfigError(f"{self.where}: unknown key(s): {', '.join(sorted(self.data))}")


def _bool(v):
    if not isinstance(v, bool):
        raise TypeError("must be true or false")
    return v


def _int(minimum):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
            raise TypeError(f"must be an integer >= {minimum}")
        return v
    return check


def _str(v):
    if not isinstance(v, str):
        raise TypeError("must be a string")
    return v


def _choice(options):
    def check(v):
        if v not in options:
            raise ValueError(f"must be one of {', '.join(repr(o) for o in options)}")
        return v
    return check


def _str_list(v):
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise TypeError("must be a list of strings")
    return list(v)


def _env_table(v):
    if not isinstance(v, dict) or not all(isinstance(x, str) for x in v.values()):
        raise TypeError("must be a table of string values")
    bad = [k for k in v if not ENV_NAME.match(k)]
    if bad:
        raise ValueError(f"invalid variable name(s): {', '.join(bad)}")
    return tuple(sorted(v.items()))


def _template(v):
    _str(v)
    try:
        v.format(**TEMPLATE_FIELDS)
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(f"invalid template (fields: {{name}}, {{parent}}, {{host}}): {exc}") from None
    return v


def _min_duration(minimum):
    def check(v):
        seconds = parse_duration(v)
        if seconds < minimum:
            raise ValueError(f"must be at least {minimum:g}s")
        return seconds
    return check


def _server_options(table: _Table) -> dict[str, Any]:
    out: dict[str, Any] = {}
    specs = {
        "permission_mode": lambda v: v if v == "" else _choice(PERMISSION_MODES)(v),
        "spawn": _choice(SPAWN_MODES),
        "capacity": _int(1),
        "settings": _str,
        "chrome": _choice(CHROME_MODES),
        "name_template": _template,
        "extra_args": lambda v: tuple(_str_list(v)),
        "env": _env_table,
        "allow_bypass": _bool,
    }
    for key, check in specs.items():
        if key in table.data:
            out[key] = table.get(key, check)
    return out


def _check_bypass(options: ServerOptions, where: str) -> None:
    if options.allow_bypass:
        return
    if options.permission_mode == "bypassPermissions":
        raise ConfigError(f"{where}: permission_mode = \"bypassPermissions\" also needs allow_bypass = true")
    # extra_args reach the command as they are: without this, they could set the mode past the check above.
    for arg in options.extra_args:
        flag = arg.split("=", 1)[0]
        if arg.startswith("-") and flag not in SAFE_EXTRA_FLAGS:
            raise ConfigError(f"{where}.extra_args: {flag} needs allow_bypass = true (use the matching key, such "
                              f"as permission_mode or settings; allowed without it: {', '.join(SAFE_EXTRA_FLAGS)})")


# -- loading -----------------------------------------------------------------
def load_config(path: Path | None, env: dict[str, str]) -> Config:
    home = Path(env["HOME"])
    config_file = path or default_config_path(env)
    paths = Paths(
        home=home,
        config_file=config_file,
        claude_json=home / ".claude.json",
        transcripts_root=home / ".claude" / "projects",
        state_file=default_state_file(env),
    )
    data: dict[str, Any] = {}
    if config_file.exists():
        try:
            data = tomllib.loads(config_file.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{config_file}: {exc}") from None
    return parse_config(data, paths)


def parse_config(data: dict[str, Any], paths: Paths) -> Config:
    home = paths.home
    root = _Table(data, "config")

    d = _Table(root.get("discovery", lambda v: v, {}), "discovery")
    discovery = Discovery(
        mode=d.get("mode", _choice(DISCOVERY_MODES), "auto"),
        roots=[expand(r, home) for r in d.get("roots", _str_list, ["~"])],
        depth=d.get("depth", _int(0), 0),
        require_trust=d.get("require_trust", _bool, True),
        require_history=d.get("require_history", _bool, True),
        active_within=d.get("active_within", lambda v: None if v == "" else _min_duration(1)(v), None),
        allow=d.get("allow", _str_list, []),
        deny=d.get("deny", _str_list, []),
        interval=d.get("interval", _min_duration(5), 60.0),
        max_servers=d.get("max_servers", _int(0), 0),
    )
    d.done()

    t = _Table(root.get("defaults", lambda v: v, {}), "defaults")
    defaults = ServerOptions(**_server_options(t))
    t.done()
    _check_bypass(defaults, "defaults")

    s = _Table(root.get("supervisor", lambda v: v, {}), "supervisor")
    backoff = _Table(s.get("restart_backoff", lambda v: v, {}), "supervisor.restart_backoff")
    supervisor = SupervisorOptions(
        backoff_base=backoff.get("base", _min_duration(1), 5.0),
        backoff_max=backoff.get("max", _min_duration(1), 300.0),
        healthy_after=backoff.get("healthy_after", _min_duration(1), 600.0),
        stop_timeout=s.get("stop_timeout", _min_duration(1), 10.0),
        min_free_memory=s.get("min_free_memory", parse_size, 0),
        on_failure=s.get("on_failure", _str, ""),
        on_failure_after=s.get("on_failure_after", _int(1), 3),
        claude_bin=s.get("claude_bin", _str, "claude"),
        log_format=s.get("log_format", _choice(LOG_FORMATS), "text"),
        restart_on_update=s.get("restart_on_update", _choice(UPDATE_MODES), "idle"),
        idle_after=s.get("idle_after", _min_duration(60), 1800.0),
    )
    backoff.done()
    s.done()
    if supervisor.backoff_max < supervisor.backoff_base:
        raise ConfigError("supervisor.restart_backoff: max must be >= base")

    projects: list[ProjectEntry] = []
    raw_projects = root.get("project", lambda v: v, [])
    if not isinstance(raw_projects, list):
        raise ConfigError("project must be an array of tables ([[project]])")
    for index, raw in enumerate(raw_projects):
        p = _Table(raw, f"project[{index}]")
        raw_path = p.get("path", _str)
        if raw_path is None:
            raise ConfigError(f"project[{index}]: path is required")
        entry = ProjectEntry(
            path=expand(raw_path, home),
            enabled=p.get("enabled", _bool, True),
            overrides=_server_options(p),
        )
        p.done()
        if any(e.path == entry.path for e in projects):
            raise ConfigError(f"project[{index}]: {entry.path} is declared twice")
        projects.append(entry)
        _check_bypass(replace(defaults, **entry.overrides), f"project[{index}]")
    root.done()
    if discovery.mode == "list" and not projects:
        raise ConfigError("discovery.mode = \"list\" needs at least one [[project]]")
    return Config(paths, discovery, defaults, projects, supervisor)


def dumps_json(cfg: Config) -> str:
    return json.dumps(cfg.as_dict(), indent=2)
