# job-finder-tool

Python automation for **Internshala-only fresh job posts to Telegram** plus a
**broad-discovery, SMTP-verified HR/recruiter application mailer**.

No credentials, personal profile data, contact lists, logs, browser sessions or
resume PDFs are included in this repository.

## What it does

1. **Telegram job feed (`agents.py` / `jobfeed.py`)**
   - Sources are strictly limited to `Internshala` and `Internshala (fresh)`.
   - Filters for fresher/junior, India-based, resume-relevant roles; removes stale
     and duplicate postings using a local state file in `DATA_DIR`.
   - Posts new jobs to a Telegram bot chat via `TELEGRAM_BOT_TOKEN` /
     `TELEGRAM_CHAT_ID`.
   - Optionally attaches a tailored PDF when `RESUME_TEMPLATE_PROJECT` points to
     an external `build_resume.py` template project.

2. **HR mail pipeline (`daily_mail_run.py` / `auto_mailer.py`)**
   - Broad discovery from Internshala company pages and public web search for
     HR / recruiting / talent / careers role mailboxes — never guessed addresses.
   - Every discovered address is checked with an SMTP `RCPT TO` probe against
     your configured mail account; only accepted addresses are promoted to the
     send pool.
   - Deduplicates by `(company, email)` and by company; caps **200 successful
     sends per calendar day** counted from an append-only local log.
   - Attaches `RESUME_PDF_PATH` and builds the body from `PROFILE_PATH`.
   - **Dry-run by default** (`MAIL_DRY_RUN=true`); automated daily sending is off
     unless explicitly enabled.

## Setup

Requires Python 3.10+ (tested on 3.13).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # Windows: copy .env.example .env
```

Edit `.env` with your Telegram bot token/chat ID, SMTP app password, local
profile JSON path, and resume PDF path.

### Run one Telegram cycle

```bash
python agents.py 20
```

### Run continuous scheduler (with optional watchdog)

```bash
python jobfeed_scheduler.py
# in a second terminal:
python jobfeed_watchdog.py
```

### Mail discovery + verification (safe, no sending)

```bash
python daily_mail_run.py --no-verify     # discovery only
python daily_mail_run.py                # discovery + SMTP verification + dry-run
```

### Send verified mails (explicit opt-in)

Set `MAIL_DRY_RUN=false` in `.env`, then:

```bash
python auto_mailer.py dry                # preview only
python auto_mailer.py send "Software Engineer / Python / AI-ML (Fresher)" 30
```

## Runtime state

All volatile state (seen jobs, send log, verified/contact pools, caches, logs,
tailored resumes) is written to `DATA_DIR` (default `%LOCALAPPDATA%\JobFeed` on
Windows, `$HOME/.jobfeed` elsewhere). It is intentionally outside the repo so
personal data is never committed and OneDrive sync cannot lock state files.

## Safety notes

- See [SECURITY.md](SECURITY.md) before publishing or sharing credentials.
- If you ever committed a Telegram token, SMTP app password, session cookie or
  personal contact list, **rotate/revoke it immediately** and clean git history.
