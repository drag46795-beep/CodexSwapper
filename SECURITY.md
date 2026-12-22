# Security Policy

## Privacy & Token Handling

CodexSwapper is a **local-first** desktop tool:

- Profile files (`auth.json` snapshots) are stored exclusively on your computer in `%USERPROFILE%\.codex-accounts\profiles\` (or `$CODEX_SWAP_HOME`).
- Tokens (`access_token`, `refresh_token`, `id_token`) are **never** rendered in the UI, written to logs, or sent to any third-party servers.
- Usage quota requests are sent strictly read-only (`GET`) to `https://chatgpt.com/backend-api/wham/usage` using each profile's own token.
- Before overwriting `%USERPROFILE%\.codex\auth.json` (on swap, restore, or relogin), an automatic backup is saved locally in `%USERPROFILE%\.codex-accounts\backups\`.
- Always verify that `auth.json`, `.codex/`, and `.codex-accounts/` are never committed to Git.

## Reporting a Vulnerability

If you discover a security issue, please open a private security advisory in the repository rather than posting sensitive details publicly.
