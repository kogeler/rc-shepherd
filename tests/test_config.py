import json
import os
import re
from pathlib import Path

import pytest

from rc_shepherd import units
from rc_shepherd.config import (
    ConfigError,
    ServerOptions,
    default_config_path,
    default_state_file,
    dumps_json,
    example_config,
    expand,
    load_config,
)


# -- units -------------------------------------------------------------------
@pytest.mark.parametrize("value, seconds", [(90, 90.0), (1.5, 1.5), ("90s", 90), ("5m", 300), ("1.5h", 5400),
                                            ("30d", 2592000), ("1w", 604800), ("250ms", 0.25), (" 2 M ", 120)])
def test_parse_duration(value, seconds):
    assert units.parse_duration(value) == seconds


@pytest.mark.parametrize("value", [True, "5", "5x", "", None, [1]])
def test_parse_duration_rejects(value):
    with pytest.raises((ValueError, TypeError)):
        units.parse_duration(value)


@pytest.mark.parametrize("value, size", [(0, 0), (512, 512), ("1GiB", 2**30), ("512MiB", 2**29),
                                         ("2G", 2 * 10**9), ("10kb", 10000), ("7", 7)])
def test_parse_size(value, size):
    assert units.parse_size(value) == size


@pytest.mark.parametrize("value", [False, "1 parsec", 1.5, None])
def test_parse_size_rejects(value):
    with pytest.raises((ValueError, TypeError)):
        units.parse_size(value)


@pytest.mark.parametrize("seconds, text", [(42, "42s"), (125, "2m 5s"), (3700, "1h 1m"), (90000, "1d 1h")])
def test_format_duration(seconds, text):
    assert units.format_duration(seconds) == text


# -- paths ---------------------------------------------------------------------
def test_default_paths(home, tmp_path):
    env = {"HOME": str(home)}
    assert default_config_path(env) == home / ".config" / "rc-shepherd" / "config.toml"
    assert default_state_file(env).name == "state.json"
    assert default_config_path({"HOME": "/h", "XDG_CONFIG_HOME": "/x"}) == Path("/x/rc-shepherd/config.toml")
    assert default_state_file({"XDG_RUNTIME_DIR": "/run/u"}) == Path("/run/u/rc-shepherd/state.json")
    assert default_state_file({"XDG_RUNTIME_DIR": ""}) == Path(f"/tmp/rc-shepherd-{os.getuid()}/state.json")


def test_private_dir(tmp_path, monkeypatch):
    from rc_shepherd.config import UnsafeStateDir, private_dir
    folder = tmp_path / "run" / "state"
    assert private_dir(folder) is False and not folder.exists()
    assert private_dir(folder, create=True) is True
    assert oct(folder.stat().st_mode & 0o777) == "0o700"
    folder.chmod(0o777)  # ours but open: closed again
    assert private_dir(folder) is True and oct(folder.stat().st_mode & 0o777) == "0o700"
    link = tmp_path / "link"
    link.symlink_to(folder)
    plain = tmp_path / "file"
    plain.write_text("")
    for bad in (link, plain):
        with pytest.raises(UnsafeStateDir):
            private_dir(bad)
    monkeypatch.setattr(os, "getuid", lambda: 12345)  # owned by someone else
    with pytest.raises(UnsafeStateDir, match="not a folder owned by you"):
        private_dir(folder, create=True)


def test_expand(home):
    assert expand("~", home) == home
    assert expand("~/a", home) == home / "a"
    assert expand("/abs", home) == Path("/abs")
    with pytest.raises(ConfigError, match="must be absolute"):
        expand("relative", home)


# -- loading -------------------------------------------------------------------
def test_defaults_without_file(env, home):
    cfg = load_config(None, env)
    assert cfg.discovery.mode == "auto" and cfg.discovery.roots == [home] and cfg.discovery.depth == 0
    assert cfg.defaults == ServerOptions()
    assert cfg.projects == [] and cfg.supervisor.claude_bin == "claude"
    assert cfg.paths.claude_json == home / ".claude.json"


def test_example_config_matches_defaults(load):
    cfg = load(example_config())
    assert cfg.defaults == ServerOptions()
    assert cfg.discovery.active_within is None and cfg.supervisor.min_free_memory == 0


def test_full_config(load, home):
    cfg = load("""
[discovery]
mode = "auto"
roots = ["~/projects", "/srv/code"]
depth = 2
require_trust = false
require_history = false
active_within = "30d"
allow = ["a*"]
deny = ["*-old"]
interval = "2m"
max_servers = 4

[defaults]
permission_mode = "acceptEdits"
spawn = "worktree"
capacity = 4
settings = "~/rc.json"
chrome = "off"
name_template = "{host}-{name}"
extra_args = ["--verbose"]
env = { B = "2", A = "1" }

[[project]]
path = "~/projects/alpha"
permission_mode = "plan"

[[project]]
path = "/srv/code/beta"
enabled = false
permission_mode = "bypassPermissions"
allow_bypass = true

[supervisor]
restart_backoff = { base = "1s", max = "1m", healthy_after = "5m" }
stop_timeout = "3s"
min_free_memory = "1GiB"
on_failure = "notify {name}"
on_failure_after = 2
claude_bin = "/opt/claude"
idle_after = "10m"
log_format = "json"
""")
    d = cfg.discovery
    assert d.roots == [home / "projects", Path("/srv/code")] and d.depth == 2
    assert (d.require_trust, d.require_history, d.active_within, d.interval, d.max_servers) == (
        False, False, 2592000.0, 120.0, 4)
    assert cfg.defaults.env == (("A", "1"), ("B", "2")) and cfg.defaults.extra_args == ("--verbose",)
    alpha = cfg.options_for(home / "projects" / "alpha")
    assert alpha.permission_mode == "plan" and alpha.spawn == "worktree"
    beta = cfg.entry_for(Path("/srv/code/beta"))
    assert beta.enabled is False and cfg.options_for(beta.path).allow_bypass
    assert cfg.options_for(Path("/elsewhere")) == cfg.defaults
    s = cfg.supervisor
    assert (s.backoff_base, s.backoff_max, s.healthy_after, s.stop_timeout) == (1, 60, 300, 3)
    assert (s.min_free_memory, s.on_failure_after, s.log_format, s.idle_after) == (2**30, 2, "json", 600)
    dumped = dumps_json(cfg)
    assert '"permission_mode": "plan"' in dumped and '"A": "<hidden>"' in dumped and '"1"' not in dumped


@pytest.mark.parametrize("text, message", [
    ("nope = 1", "config: unknown key(s): nope"),
    ("discovery = 1", "discovery must be a table"),
    ("[discovery]\nmode = \"x\"", "discovery.mode: must be one of"),
    ("[discovery]\nroots = \"~\"", "discovery.roots: must be a list"),
    ("[discovery]\nroots = [\"rel\"]", "must be absolute"),
    ("[discovery]\ndepth = -1", "discovery.depth: must be an integer >= 0"),
    ("[discovery]\nrequire_trust = 1", "must be true or false"),
    ("[discovery]\ninterval = \"1s\"", "must be at least 5s"),
    ("[discovery]\nactive_within = \"soon\"", "invalid duration"),
    ("[discovery]\nmax_servers = -1", "max_servers"),
    ("[discovery]\nextra = 1", "discovery: unknown key(s): extra"),
    ("[defaults]\npermission_mode = \"yolo\"", "defaults.permission_mode"),
    ("[defaults]\npermission_mode = \"bypassPermissions\"", "allow_bypass = true"),
    ("[defaults]\nspawn = \"session\"", "defaults.spawn"),
    ("[defaults]\ncapacity = true", "defaults.capacity"),
    ("[defaults]\nsettings = 1", "must be a string"),
    ("[defaults]\nchrome = \"maybe\"", "defaults.chrome"),
    ("[defaults]\nname_template = \"{nope}\"", "invalid template"),
    ("[defaults]\nname_template = \"{\"", "invalid template"),
    ("[defaults]\nname_template = 3", "must be a string"),
    ("[defaults]\nenv = { A = 1 }", "table of string values"),
    ("[defaults]\nenv = { \"1A\" = \"x\" }", "invalid variable name"),
    ("[defaults]\nfoo = 1", "defaults: unknown key(s): foo"),
    ("[supervisor]\nrestart_backoff = { base = \"10s\", max = \"5s\" }", "max must be >= base"),
    ("[supervisor]\nrestart_backoff = { jitter = 1 }", "restart_backoff: unknown key(s): jitter"),
    ("[supervisor]\nmin_free_memory = \"lots\"", "invalid size"),
    ("[supervisor]\non_failure_after = 0", "on_failure_after"),
    ("[supervisor]\nidle_after = \"30s\"", "supervisor.idle_after: must be at least 60s"),
    ("[supervisor]\nlog_format = \"xml\"", "log_format"),
    ("[supervisor]\nfoo = 1", "supervisor: unknown key(s): foo"),
    ("project = 1", "array of tables"),
    ("[[project]]\nenabled = true", "path is required"),
    ("[[project]]\npath = \"/a\"\nfoo = 1", "project[0]: unknown key(s): foo"),
    ("[[project]]\npath = \"/a\"\n[[project]]\npath = \"/a\"", "declared twice"),
    ("[[project]]\npath = \"/a\"\npermission_mode = \"bypassPermissions\"", "project[0]: permission_mode"),
    # Permissions changed through extra_args instead, as separate or `=` arguments, or hidden behind a safe flag.
    ("[defaults]\nextra_args = [\"--permission-mode\", \"bypassPermissions\"]",
     "defaults.extra_args: --permission-mode needs allow_bypass = true"),
    ("[defaults]\nextra_args = [\"--permission-mode=plan\"]", "defaults.extra_args: --permission-mode needs"),
    ("[defaults]\nextra_args = [\"--settings\", \"/tmp/s.json\"]", "defaults.extra_args: --settings needs"),
    ("[defaults]\nextra_args = [\"--debug-file\", \"--settings=/tmp/s.json\"]", "extra_args: --settings needs"),
    ("[defaults]\nextra_args = [\"--\", \"--settings\"]", "defaults.extra_args: -- needs"),
    ("[[project]]\npath = \"/a\"\nextra_args = [\"--dangerously-skip-permissions\"]",
     "project[0].extra_args: --dangerously-skip-permissions needs"),
    ("[[project]]\npath = \"/a\"\nextra_args = [\"--some-future-flag\"]", "project[0].extra_args: --some-future-flag"),
    ("[discovery]\nmode = \"list\"", "needs at least one"),
    ("[discovery\n", "config.toml"),
])
def test_invalid_config(load, text, message):
    with pytest.raises(ConfigError, match=re.escape(message)):
        load(text)


def test_extra_args_safe_flags_and_allow_bypass(load):
    safe = ["--verbose", "-d", "--debug=api,hooks", "--debug-file", "/tmp/rc.log", "--no-create-session-in-dir",
            "--remote-control-session-name-prefix=box"]
    assert load(f"[defaults]\nextra_args = {json.dumps(safe)}\n").defaults.extra_args == tuple(safe)
    cfg = load('[[project]]\npath = "/a"\nallow_bypass = true\nextra_args = ["--settings", "/tmp/s.json"]\n')
    assert cfg.options_for(Path("/a")).extra_args == ("--settings", "/tmp/s.json")


def test_list_mode_with_projects(load):
    cfg = load('[discovery]\nmode = "list"\n[[project]]\npath = "/a"\n')
    assert cfg.discovery.mode == "list" and cfg.projects[0].path == Path("/a")


def test_active_within_empty_string(load):
    assert load('[discovery]\nactive_within = ""\n').discovery.active_within is None
