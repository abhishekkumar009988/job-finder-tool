"""Watchdog: keeps jobfeed_scheduler.py alive even if it hangs.

Checks (every CHECK_EVERY_S seconds) the scheduler process AND the age of the
latest logged cycle. If the scheduler died, or has not logged a cycle for
STALE_S seconds, the scheduler process tree is killed and a fresh one starts.

Run this file via a loop/.bat so even the watchdog gets restarted.
"""
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import config as C

BASE = Path(__file__).resolve().parent
DATA = C.DATA_DIR
CLI_LOG = DATA / "jobfeed_cron.log"
PID_FILE = DATA / "scheduler.pid"
BORN_FILE = DATA / "scheduler.born"
WLOG = DATA / "watchdog.log"
STALE_S = C.env_int("WATCHDOG_STALE_SECONDS", 360, lo=60, hi=3600)
CHECK_EVERY_S = C.env_int("WATCHDOG_CHECK_SECONDS", 30, lo=5, hi=300)
TAIL_BYTES = 2 * 1024 * 1024  # read from end so busy stdout cannot hide cycle lines
CYCLE_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] cycle "
)

if os.name == "nt":
    CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
else:
    CREATE_NO_WINDOW = 0


def wlog(m):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] watchdog: {m}"
    print(line, flush=True)
    try:
        with WLOG.open("a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    except Exception:
        pass


def read_pid():
    try:
        return int(PID_FILE.read_text().strip())
    except Exception:
        return None


def write_pid(pid):
    try:
        if pid is None:
            PID_FILE.unlink(missing_ok=True)
            BORN_FILE.unlink(missing_ok=True)
        else:
            PID_FILE.write_text(str(pid), encoding="utf-8")
            BORN_FILE.write_text(str(time.time()), encoding="utf-8")
    except Exception:
        pass


def born_time():
    try:
        return float(BORN_FILE.read_text().strip())
    except Exception:
        return None


def pid_alive(pid):
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        return str(pid) in (r.stdout or "")
    except Exception:
        return True  # unsure -> leave it alone


def last_cycle_age():
    """Seconds since the newest 'cycle' line in the scheduler log, or None."""
    try:
        with CLI_LOG.open("rb") as f:
            f.seek(max(0, CLI_LOG.stat().st_size - TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
        for line in reversed(tail.splitlines()):
            m = CYCLE_RE.match(line)
            if m:
                ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                return max(0.0, (datetime.now() - ts).total_seconds())
    except Exception:
        return None
    return None


def kill_tree(pid):
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW,
            )
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def ensure():
    pid = read_pid()
    alive = pid_alive(pid)
    age = last_cycle_age()
    stale = False
    if age is None or age > STALE_S:
        # A freshly spawned scheduler needs time for its first cycle.
        born = born_time()
        if born is not None and (time.time() - born) < STALE_S:
            stale = False
        else:
            stale = True

    if pid and (not alive or stale):
        wlog(f"restarting scheduler pid={pid} alive={alive} stale={stale} "
             f"(last cycle {int(age) if age is not None else '?'}s ago)")
        kill_tree(pid)
        pid = None
        write_pid(None)

    if not pid_alive(pid):
        kwargs = {"cwd": str(BASE)}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        p = subprocess.Popen(
            [sys.executable, str(BASE / "jobfeed_scheduler.py")], **kwargs
        )
        write_pid(p.pid)
        wlog(f"scheduler started pid={p.pid}")


def main():
    # Singleton guard so duplicate autostart entries never fight.
    lock = DATA / "watchdog.pid"
    try:
        other = int(lock.read_text(encoding="utf-8").strip())
    except Exception:
        other = None
    if other and other != os.getpid() and pid_alive(other):
        print(f"watchdog already running (pid {other}); exiting.", flush=True)
        return
    try:
        lock.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    wlog("watchdog online (checks every %ss)" % CHECK_EVERY_S)
    while True:
        try:
            ensure()
        except Exception as e:
            wlog(f"check failed: {type(e).__name__} {str(e)[:80]}")
        time.sleep(CHECK_EVERY_S)


if __name__ == "__main__":
    main()
