# Changelog – FinPlus+ Personal Finance (App #5)

Follows Keep a Changelog and SemVer (see _SYSTEM_STANDARDS).

## [1.1.0] – 2026-12-01T13:35:00+05:30
### Added
- INDmoney token keeper (`src/broker/token_keeper.py`): App #5 on Render is now the ONLY FinPlus+ service that logs in to INDmoney via TOTP. Turned on only when `INDMONEY_AUTH_ROLE=master`; a laptop copy never logs in.
- Token stored in the app database (`broker_tokens` table), so a Render restart does not force a new broker login. Renewed when under 30 minutes of life remain; checked every 5 minutes.
- `GET /api/broker/token-status` – safe status (no token).
- `GET /api/auth/token` – token for other FinPlus+ apps; requires `Authorization: Bearer <ADMIN_TOKEN>`. No built-in fallback password; HTTPS only on Render.
- Shared helper for other apps: `D:\AI_APPS\_SYSTEM_STANDARDS\shared\token_consumer.py`.
- Tests: `tests/test_token_keeper.py` (7 tests).
### Changed
- `requirements.txt`: added pyotp, python-dotenv. `render.yaml`: added keeper env vars. `.gitignore`: token files.
### Backup
- Pre-change copies in `backups/pre_token_keeper_20261201/`.
