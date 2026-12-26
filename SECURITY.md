# Security

This repository is intentionally source-only. The `.gitignore` blocks secrets,
personal data, runtime state and logs.

## Never commit

- `.env`, `.telegram_config.json`, `_email_config.json`
- `_my_profile.json`, resume PDFs, `_tailored_resumes/`
- `_verified_emails.json`, `_hr_contacts.json`, `_sent_emails.json`,
  `_mailer_log.jsonl`, `_hr_candidates.json`
- browser cookies/sessions (`.linkedin_cookies.json`, `.instagram_session.json`,
  `cookies.txt`, `.chrome_wa_profile/`)
- logs (`.log`, `.jsonl`), caches and `__pycache__/`

## Secret handling

- Credentials are read from environment variables or a gitignored `.env` file
  via `config.py`.
- Legacy local JSON config files (if present on the author's machine) are
  supported only as an optional fallback and are gitignored.
- Plaintext credential saving via `auto_mailer.py config` is disabled.

## Safe defaults

- `MAIL_DRY_RUN=true` — `python auto_mailer.py send` refuses to send until you
  explicitly set `MAIL_DRY_RUN=false`.
- `MAIL_AUTOMATION_ENABLED=false` — the scheduler never auto-sends mail by default.
- `DAILY_MAIL_CAP=200` — hard upper bound on successful sends per day.
- `TELEGRAM_SOURCES_ONLY` is enforced in both `agents.py` and `jobfeed.py`
  (`SOURCES` contains only the two Internshala feeds) and `TELEGRAM_DAILY_CAP`
  defaults to 200.
- Only SMTP-verified role-based HR/recruiting mailboxes are promoted for sending;
  guessed addresses are excluded.

## If a secret leaks

1. Revoke the Telegram bot token via `@BotFather` (`/revoke`) and create a new bot.
2. Revoke the Gmail app password in Google Account → Security → App passwords.
3. Rotate any other exposed token/cookie, then rewrite git history or delete and
   recreate the public repository before pushing clean code.
