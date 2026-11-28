# Security

Emerit runs on the player's machine only: no server, no account, no listening socket. It reads the game journals
(read-only), receives the EDDN feed, queries a few public data services over HTTPS and posts to Discord webhooks
only on the player's action or explicit opt-in. Webhook addresses are encrypted with Windows DPAPI for the user's
session.

## Reporting a vulnerability

If you find a way for Emerit to leak journal data, to write outside its data folder, to reach a host that is not in
its allowlist (`src/emerit/net.py`), or to expose a webhook token, please write privately through the contact on the
project page (<https://allira.space/emerit>) rather than in public; once the repository is public, a private security
advisory (GitHub › Security › Report a vulnerability) works too. Include the steps, the version and, for a
packaged build, the build identifier shown in Actions › About. For the CLI, use `emerit --version`.
If relevant, include the lines from `logs\emerit.log` with personal details removed.

You will get an answer within a week. Fixes ship as a patch release with a changelog entry.

## Scope notes

- The executable is not code-signed: verify downloads with the `SHA256SUMS` file published with each release on the
  project page.
- The database (`%LOCALAPPDATA%\Emerit\emerit.sqlite3`) contains your retained journal events and readings; it is
  yours and never leaves the machine. Protect it like any personal file.
