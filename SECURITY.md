# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. You should get an answer within a week.

Only the latest commit of `main` is supported.

## Scope

rouseabout starts the official `claude remote-control` for your own user, on your own machine. It never reads, stores or forwards Claude credentials or session tokens. The security design (what can be reached, how the hub is restricted, what the configuration can do) is in [doc/security.md](doc/security.md).
