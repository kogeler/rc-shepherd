# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. You should get an answer within a week.

Only the latest commit of `main` is supported.

## Scope and design

rc-shepherd starts the official `claude remote-control` command for your own user, on your own machine. It never reads, stores or forwards Claude credentials or session tokens.

- Sessions run with your user's rights. Anyone who can use your Claude account can use them: keep `permission_mode` empty or `auto` unless you understand `bypassPermissions` (which also needs `allow_bypass = true`, like any `extra_args` flag that could change permissions).
- The state folder (`$XDG_RUNTIME_DIR/rc-shepherd`, or `/tmp/rc-shepherd-<uid>` without it) must be a real folder owned by you; rc-shepherd refuses any other and closes it to other users. The CLI only signals a pid that runs rc-shepherd.
- Commands from the configuration (`on_failure`) run without a shell; the configuration file itself is trusted: protect it like your shell profile. `doctor` lists the options that run code or change what sessions may do (`extra_args`, `env`, `settings`, `on_failure`, `claude_bin`).
- `env` values reach the server and every session, which can read them: keep secrets out of it. `config show`, the `--json` outputs and the state file show the variable names only.
- The service runs Python with `-P`, so modules in its working folder (your home folder) are never imported; `doctor` reports a unit written without it.
- The standalone executables are built in CI from the tagged commit, with PyInstaller pinned by hash, and smoke-tested before they are published; check them against the release's `SHA256SUMS.txt`. Programs they start get the caller's `LD_LIBRARY_PATH`, not the libraries unpacked from the executable.
- Servers and sessions look programs up in the `PATH` written into the unit (or set in `env`). `service install` and `doctor` warn about empty or relative entries and about folders that another user owns or can write to.
- `install.sh` installs the checkout it belongs to (or `--source`), only under your home folder, never with `sudo`. Its only download is the build backend, at the versions and hashes pinned in `requirements/build.txt`. Read it before running it.
- The service logs the servers' output to your user journal, which can include Remote Control links: do not share those logs.
