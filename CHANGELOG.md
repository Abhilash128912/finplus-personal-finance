# Changelog – FinPlus+ Personal Finance (App #5)

Follows Keep a Changelog and SemVer (see _SYSTEM_STANDARDS).

## [Unreleased]
### Added (30-Dec-2026, login, asked for by Abhilash on 30-Dec; NOT live until approved)
- The website and the phone app ask for one password. It is set as APP_PASSWORD in Render (12 characters or more) and is never in this code. Without it the app stays closed.
- Every address that shows or changes figures, including backup and restore, now refuses anyone not signed in. New addresses are closed by default.
- Signed in for 30 days per browser or phone. Changing the password signs everyone out. After 8 wrong passwords there is a 15 minute wait.
- The other apps collect the INDmoney login exactly as before, with their own key (ADMIN_TOKEN). That key does not open the accounts.
- Phone app 3.2.0 and older cannot sign in; 3.3.0 or newer is needed once this is live. No figure or calculation changed.

### Changed (30-Dec-2026)
- New card look, shared by all the apps: black page, charcoal cards, brass buttons, green cards for gains and red for losses, with an arrow so colour is not the only sign. Looks only: no figure, rule, link or page changed. The accent colour goes from blue to brass.

### Fixed (28-Dec-2026, Abhilash's OK of 28-Dec)
- Loan payments: paying interest now reduces the interest due. Before, it was booked as a second expense and the loan did not come down.
- Repaying principal keeps the interest already earned on it. Before, that past interest disappeared from the loan.
- A payment above what is due, or from an account that is not a bank or cash account, is refused. A payment saves completely or not at all.
- New table loan_payments (empty at start); payments are included in backup and restore. No existing entry was changed: no loan payment had been recorded.

### Changed (28-Dec-2026, Abhilash's OK of 28-Dec)
- Income & Expense tab shows this month's income, expenses, loan interest and Net Period Surplus after interest, the same figure as the top box.
- The running total is now named "Surplus to date (before loan interest)". No accounting entries changed.

### Fixed (28-Dec-2026, Abhilash's OK of 28-Dec)
- Net Period Surplus box always shows this month's surplus after loan interest. The P&L tab loader no longer overwrites it with the figure before interest.

### Changed (28-Dec-2026, new look, Abhilash's OK of 28-Dec)
- New design for the header, summary cards, tabs and Balance Sheet; cards on the other tabs match. Styles are in frontend/theme.css.
- Design only: no change to calculations, database, API or account data. Gold Loan Safety is red only when it is HIGH.
- Backup: branch backup/before-new-look-2026-12-28.

### Changed (26-Dec-2026, no made-up numbers, Abhilash's OK of 26-Dec)
- Screens show dashes or NO DATA until the real figure arrives: books balanced, number of accounts, gold rate, gold loan safety.
- The gold rate shows where it came from and when it was read. 24K and 18K are no longer calculated from the 22K rate.
- The four phone alerts read NOT RUNNING, because nothing sends them.
- A new fund without a live AMFI price reads NO DATA, and its SIP waits for a real price.
- A loss on mutual funds is shown as a loss, not with a plus sign.
- New test file tests/test_no_made_up_numbers.py. Backup: branch backup/before-no-made-up-numbers-2026-12-26.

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
