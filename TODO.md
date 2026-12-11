# TODO

Open items only.

- [ ] Enable private vulnerability reporting on GitHub (Settings, Code security). It is
  off, so the reporting link in `SECURITY.md` and `.github/ISSUE_TEMPLATE/config.yml`
  leads nowhere, and issues are disabled too.
- [ ] At deployment, narrow `roots`, `project_marker`, `allow` and `deny` to the projects
  the hub may start: by default (`roots = ["~"]`), whoever gets into the Claude account
  can start any trusted project in the home folder through the hub.
- [ ] Check in the Claude app that the environment `start_session` returns can be picked
  and used, how a `{parent}/{name}` name is shown, and the memory of an idle server with
  and without `create_session`. (Already checked with Claude Code 2.1.341: the hub's
  sessions get only `Read` and the four MCP tools, cannot read outside their folder,
  load `CLAUDE.md`, and run from the read-only folder with their own configuration.)

- [ ] After the first release that goes to PyPI (0.10.0): check the PyPI page (the README
  renders, the demo image shows), the files' attestations, `uv tool install rouseabout`
  in a clean environment, and the MCP Registry entry
  (`https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.kogeler/rouseabout`).
  On the GitHub environment `pypi` (the release workflow creates it at its first run),
  restrict the deployment branches to `main` (PyPI trusts the workflow file and the
  environment, whatever the branch), and consider required reviewers.
- [ ] Try `rouseabout mcp` from a real MCP client (`claude mcp add rouseabout -- rouseabout
  mcp`): the four tools, and `uvx rouseabout mcp` once the package is on PyPI.

## Optional: architectural changes (only if the tool proves useful)

Each item here means a large rewrite.

### Move the config and the install out of the user's reach

- [ ] Design a root-owned layout: the config in `/etc/rouseabout/`, a system unit with
  `User=`, and the venv outside the home folder (e.g. `/opt/rouseabout`).

Why: everything rouseabout trusts (config, user unit, venv) lives in the home folder, so
anything running as the user can change it, for example a session after a prompt
injection. The config can run commands (`on_failure`, `claude_bin`, `settings` hooks);
`doctor` only makes them visible. Making the files owned by root is not enough while they
stay in the home folder: the user can rename the parent folder and create a new one.

What has to change:

- `service.py` writes a user unit and calls `systemctl --user`, and `inside_unit`
  detects a user-unit cgroup;
- `install.sh` installs into `~/.local` and never uses `sudo`;
- a system unit has no `XDG_RUNTIME_DIR`, so the CLI and the supervisor would disagree
  on the state path (`default_state_file` in `config.py`);
- the hub's folder and login (`~/.local/state/rouseabout`) would move with it.
