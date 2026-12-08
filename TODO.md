# TODO

Open items only. The security audit of 0.6.1 and the fixes made after it are described
in `CHANGELOG.md` (0.7.0) and pull request #1.

- [ ] Enable private vulnerability reporting on GitHub (Settings, Code security). It is
  off, so the reporting link in `SECURITY.md` and `.github/ISSUE_TEMPLATE/config.yml`
  leads nowhere, and issues are disabled too.
- [ ] At deployment, use `mode = "list"` with explicit `[[project]]` entries unless every
  project should be reachable. By default (`mode = "auto"`, `roots = ["~"]`), every
  trusted project in the home folder that has Claude sessions is served, so whoever gets
  into the Claude account can open a session in any of them.

## Optional: architectural changes (only if the tool proves useful)

Each item here means a large rewrite.

### Move the config and the install out of the user's reach

- [ ] Design a root-owned layout: the config in `/etc/rc-shepherd/`, a system unit with
  `User=`, and the venv outside the home folder (e.g. `/opt/rc-shepherd`).

Why: everything rc-shepherd trusts (config, user unit, venv) lives in the home folder, so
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
- `enable` and `disable` write the config, so they would need root.
