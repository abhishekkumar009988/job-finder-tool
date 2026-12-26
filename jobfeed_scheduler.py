"""Background scheduler: runs agents.py on an interval to post Internshala jobs
to Telegram.

The daily HR-mail discovery + verified application mailer runs once per day ONLY
when MAIL_AUTOMATION_ENABLED=true AND MAIL_DRY_RUN=false explicitly. Live email
sending is opt-in by design.
"""
import json
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

import config as C

BASE = Path(__file__).resolve().parent
LOG = C.DATA_DIR / "jobfeed_cron.log"
INTERVAL_MIN = C.env_int("SCHEDULER_INTERVAL_MIN", 0, lo=0, hi=1440)
BATCH = C.env_int("SCHEDULER_BATCH", 20, lo=1, hi=100)

MAIL_FLAG = BASE / "_mail_automation.json"  # legacy opt-in flag (gitignored)
MAIL_LAST = C.DATA_DIR / "daily_mail_last_run.txt"
MAIL_HOUR = 9  # run once after 09:00 local time


def log(m):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {m}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def mailer_enabled():
    if C.MAIL_AUTOMATION_ENABLED:
        return True
    try:
        cfg = json.loads(MAIL_FLAG.read_text(encoding="utf-8-sig"))
        return bool(cfg.get("enabled"))
    except (OSError, ValueError):
        return False


def maybe_run_mailer():
    if not mailer_enabled():
        return
    if C.MAIL_DRY_RUN:
        log("daily mailer skipped: MAIL_AUTOMATION_ENABLED=true requires MAIL_DRY_RUN=false")
        return

    today = date.today().isoformat()
    if MAIL_LAST.exists() and MAIL_LAST.read_text(encoding="utf-8").strip() == today:
        return
    if datetime.now().hour < MAIL_HOUR:
        return

    log("daily mailer: starting discovery + verified sends")
    try:
        result = subprocess.run(
            [sys.executable, str(BASE / "daily_mail_run.py"), "--live"],
            capture_output=True, text=True, cwd=str(BASE), timeout=3600,
        )
        for ln in (result.stdout or "").strip().splitlines()[-6:]:
            log("  mail: " + ln)
        if result.returncode == 0:
            MAIL_LAST.write_text(today, encoding="utf-8")
        else:
            log(f"daily mailer failed rc={result.returncode}: {(result.stderr or '')[:200]}")
    except Exception as e:
        log(f"daily mailer error: {type(e).__name__} {str(e)[:120]}")


def main():
    log(f"jobfeed scheduler started | every {INTERVAL_MIN}min | batch {BATCH}")
    while True:
        t0 = time.time()
        try:
            r = subprocess.run(
                [sys.executable, str(BASE / "agents.py"), str(BATCH)],
                capture_output=True, text=True, cwd=str(BASE), timeout=900,
            )
            out = (r.stdout or "").strip().splitlines()
            for ln in out[-4:]:
                log("  " + ln)
        except Exception as e:
            log(f"run failed: {type(e).__name__} {str(e)[:80]}")

        maybe_run_mailer()

        # subtract the crawl/send time so the next cycle fires on schedule
        elapsed = time.time() - t0
        nap = max(5, INTERVAL_MIN * 60 - elapsed)
        log(f"cycle {elapsed:.0f}s | sleeping {nap:.0f}s")
        time.sleep(nap)


if __name__ == "__main__":
    main()
