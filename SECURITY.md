# Security Policy

## Supported Versions

Security fixes are provided for the latest release on the `main` branch (`1.x`).

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities (such as credential leaks, URL/HTML injection, or unsafe file permissions).

Instead, report the issue privately using GitHub's **Security Advisories** feature on this repository:

`https://github.com/koraykarcan/plaza-housing-bot/security/advisories/new`

Please include:

- A clear description of the vulnerability and potential impact
- Steps to reproduce or a minimal proof of concept
- Any suggested fix if you have one

You can expect an acknowledgement within 7 days.

## Security Design Notes

- Telegram bot tokens are redacted from logs, GUI output, and exceptions.
- Config and state files are written atomically with mode `0600` on POSIX platforms.
- Environment variable overrides (`PLAZABOT_TELEGRAM_TOKEN`, `PLAZABOT_ADMIN_CHAT_ID`) are never persisted to disk.
- All remote listing fields are HTML-escaped and listing URLs are restricted to `plaza.newnewnew.space`.
- Unknown `/start` users are never auto-subscribed; admin notices are rate-limited.
