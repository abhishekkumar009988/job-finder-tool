# Job Finder · Python job feed and application tools

This project collects early-career job listings, filters them by relevance and freshness, and remembers which listings it has already delivered. The default Telegram feed uses two Internshala collectors. A separate application workflow handles contact discovery and email previews.

## Start with the offline tests

Use Python 3.10 or newer. From the repository root, create a virtual environment and install [the dependencies](requirements.txt).

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

On Windows PowerShell use `.\.venv\Scripts\Activate.ps1` to activate the environment. The [six quota tests](tests/test_quota.py) use a temporary state file, a controlled clock and mocked delivery. No account credentials are needed. These tests neither fetch listings nor send messages.

## Follow a listing

```mermaid
flowchart TD
    A[Read local counters] --> B{Quota available?}
    B -->|No| C[Stop this cycle]
    B -->|Yes| D[Collect listings in parallel]
    D --> E[Check age, location, role and duplicates]
    E --> F[Send selected jobs to Telegram]
    F -->|Success| G[Record the URL and update counters]
    F -->|Failure| H[Leave the delivery quota unchanged]
```

- [Collectors and filters](jobfeed.py) parse posting dates and deadlines, reject closed roles and check undated listings where needed. Source page changes can affect extraction.
- [The orchestrator](agents.py) collects results with a thread pool. It merges jobs by normalized title and company prefixes within a run and checks previously delivered URLs across runs. Distinct postings with similar titles can still collide.
- [Configuration](config.py) separates Telegram limits from email limits. The hourly Telegram allowance is the daily allowance divided by 24, rounded up. The daily cap still applies.

### Example with two delivery slots per hour

With `TELEGRAM_DAILY_CAP=48`, a successful second delivery fills the hour. Further runs that hour skip collection without losing the state file. A new hour resets the hourly counter, and a new local day resets both counters. A failed delivery consumes no slot. These are the cases the offline tests exercise.

## Optional live integrations

Copy `.env.example` to a private `.env` and review [the security notes](SECURITY.md) before adding credentials. Use only authorized sources and accounts.

| Mode | What happens |
| --- | --- |
| Telegram cycle | With `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` configured, `python agents.py 20` requests a batch of up to 20 listings. The available quota and cycle pacing can lower the count. This can send real messages. |
| Scheduled feed | [The scheduler](jobfeed_scheduler.py) runs repeated cycles. The optional [watchdog](jobfeed_watchdog.py) can restart the scheduler. Use a single scheduler for each state directory. |
| Email preview | `python auto_mailer.py dry` builds a preview from local inputs. Keep `MAIL_DRY_RUN=true` and `MAIL_AUTOMATION_ENABLED=false` while testing. These email settings do not disable Telegram. |
| Contact discovery | [The daily workflow](daily_mail_run.py) may contact external sources and SMTP servers even in preview mode. An accepted SMTP recipient does not prove delivery or establish that a role is open. |

The Telegram feed and [email tool](auto_mailer.py) have independent delivery controls. Live email requires an explicit sending action and disabled dry-run protection. Review the intended recipients and attachments before enabling delivery.

## Local files and limitations

- Keep `DATA_DIR` outside the repository. It stores seen URLs, delivery counters, queues, logs, contact pools and caches. The defaults are `%LOCALAPPDATA%\JobFeed` on Windows and `~/.jobfeed` elsewhere.
- Keep `PROFILE_PATH` and `RESUME_PDF_PATH` private. PDF tailoring also depends on a separate template project and the feed's resume attachment setting.
- The JSON state is local to one installation. It does not coordinate multiple independent schedulers or guarantee exactly-once delivery.
- Treat a listing as a lead. Check eligibility, deadlines and the employer's application page before applying.
