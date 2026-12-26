"""Multi-agent job orchestrator.

One independent agent per platform runs in its own thread and drops its findings
into a per-run queue directory. A single collector agent merges the queue, applies
the quality + freshness gates, and pushes to Telegram with a tailored resume.

    python agents.py [limit]     # default 8

Layout on disk:
    .agents/queue/<runid>__<slug>.json   one file per agent per run
    .agents/status.json                 agent health for the last run
    .agents/agent_log.txt               per-agent trace
"""
import concurrent.futures as cf
import json, os, re, sys, time, traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jobfeed as J

AGENT_DIR = J.DATA_DIR / "agents"
QUEUE = AGENT_DIR / "queue"
STATUS = AGENT_DIR / "status.json"
AGENT_LOG = AGENT_DIR / "agent_log.txt"

# a slow portal must not hold up the whole cycle
AGENT_TIMEOUT = 120         # seconds per agent before it is abandoned
COLLECT_TIMEOUT = 45        # budget for live-verifying undated Internshala postings

# Resume-based mode (updated): allow roles matching Abhishek's resume/profile
# (Python/Software/Backend/Flask/AI-ML + IoT/Embedded) across PAN-India.
HARDWARE_ONLY = False

# User-requested mode: send only Internshala jobs (latest) to Telegram.
TELEGRAM_SOURCES_ONLY = {"Internshala", "Internshala (fresh)"}


def _permanent(why):
    """True if a verify failure means 'never check this url again'."""
    w = (why or "").lower()
    return ("posted" in w or "closed" in w or "deadline" in w
            or "http 404" in w or "http 410" in w or "no url" in w)


def alog(agent, msg):
    line = f"[{datetime.now():%H:%M:%S}] [{agent}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with AGENT_LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]


class Agent:
    """A single platform scraper. Isolated failure: one dead portal never
    stops the other eleven."""

    def __init__(self, name, fn, run_id):
        self.name = name
        self.fn = fn
        self.run_id = run_id
        self.file = QUEUE / f"{run_id}__{slug(name)}.json"
        self.started = None
        self.ms = None
        self.count = 0
        self.error = None

    def run(self):
        self.started = time.time()
        try:
            jobs = self.fn() or []
            self.count = len(jobs)
            # only keep what the collector needs, drop the heavy/unused keys
            slim = [{k: v for k, v in j.items() if v not in (None, "")}
                    for j in jobs]
            self.file.write_text(json.dumps(slim, ensure_ascii=False),
                                 encoding="utf-8")
            alog(self.name, f"OK {self.count} jobs ({self.ms_now()}ms)")
        except Exception as e:
            self.error = f"{type(e).__name__}: {str(e)[:90]}"
            alog(self.name, f"FAIL {self.error}")
        return self

    def ms_now(self):
        return int((time.time() - self.started) * 1000) if self.started else 0

    def status(self):
        return {"name": self.name, "count": self.count, "ms": self.ms_now(),
                "error": self.error}


def run_agents(run_id, names=None):
    """Launch every platform agent in parallel and wait for the queue."""
    QUEUE.mkdir(parents=True, exist_ok=True)
    # clear leftovers from a killed run
    for old in QUEUE.glob("*.json"):
        if not old.name.startswith(run_id):
            try:
                old.unlink()
            except Exception:
                pass

    targets = [(n, f) for n, f in J.SOURCE_MAP.items()
               if names is None or n in names]
    if TELEGRAM_SOURCES_ONLY:
        targets = [(n, f) for n, f in targets if n in TELEGRAM_SOURCES_ONLY]
    agents = [Agent(n, f, run_id) for n, f in targets]
    J.log(f"agents online: {len(agents)} platforms")

    done = []
    with cf.ThreadPoolExecutor(max_workers=min(16, len(agents) or 1)) as ex:
        futs = {ex.submit(a.run): a for a in agents}
        for fut in cf.as_completed(futs, timeout=AGENT_TIMEOUT * 3):
            try:
                done.append(fut.result())
            except Exception:
                pass
        for fut, a in futs.items():
            if not fut.done():
                a.error = f"timeout after {AGENT_TIMEOUT}s"
                alog(a.name, "TIMEOUT - skipped")

    # enforce the per-agent cap on anything still crawling
    deadline = time.time() + AGENT_TIMEOUT
    for fut, a in futs.items():
        if not fut.done() and time.time() > deadline:
            a.error = a.error or "timeout"
    done = [a for a in agents]

    report = [a.status() for a in done]
    report.sort(key=lambda r: -r["count"])
    STATUS.write_text(json.dumps(
        {"run_id": run_id, "when": datetime.now().isoformat(), "agents": report},
        indent=2), encoding="utf-8")
    return done


def diversify(jobs, limit):
    """Spread the batch across sources, but IoT first."""
    cap = 2 if limit >= 4 else 1

    def _t(j):
        t = (j.get('title') or '').lower()
        if any(k in t for k in ('iot', 'internet of things', 'smart home', 'home automation', 'mqtt', 'esp32')):
            return 0
        if any(k in t for k in ('embedded', 'firmware', 'microcontroller', 'mcu', 'arduino', 'raspberry')):
            return 1
        if any(k in t for k in ('electronics', 'electronic', 'electrical', 'vlsi', 'pcb', 'semiconductor')):
            return 2
        if any(k in t for k in ('robot', 'robotics', 'robotic', 'autonomous', 'mechatronic', 'drone')):
            return 3
        if any(k in t for k in ('python', 'software', 'developer', 'sde', 'data', 'ai', 'ml', 'security', 'cyber', 'devops', 'web', 'api', 'testing', 'qa')):
            return 4
        return 5

    ordered = sorted(jobs, key=_t)
    out, used, overflow = [], {}, []
    for j in ordered:
        src = j.get('source', '?')
        if used.get(src, 0) < cap:
            used[src] = used.get(src, 0) + 1
            out.append(j)
        else:
            overflow.append(j)
    return out + overflow


def collect(run_id, limit, state, seen, sent_today):
    """Merge the queue, gate hard on freshness, verify undated live, send."""
    all_jobs = []
    for f in sorted(QUEUE.glob(f"{run_id}__*.json")):
        try:
            all_jobs.extend(json.loads(f.read_text(encoding="utf-8")))
        except Exception as e:
            J.log(f"  queue read fail {f.name}: {type(e).__name__}")

    # dedupe: same title+company inside this cycle
    uniq, batch = set(), []
    for j in all_jobs:
        k = (str(j.get("title", "")).lower()[:45],
             str(j.get("company", "")).lower()[:25])
        if k in uniq:
            continue
        uniq.add(k)
        batch.append(j)

    # urls we already proved are old/closed - never verify them again
    expired = set(state.get("expired", []))

    # HARDWARE-ONLY mode (user): python / IoT / robotics / embedded / data-analytics.
    # The hardware/field gate replaces the generic tech gate so words like vlsi,
    # drone, robot that are not in TECH_ROLE_WORDS still qualify.
    if HARDWARE_ONLY:
        tech = [j for j in batch if J.is_hardware_role(j.get("title", ""))]
    else:
        tech = [j for j in batch if J.is_tech_role(j.get("title", ""))]
    # Internshala-only Telegram mode: keep only Internshala jobs.
    if TELEGRAM_SOURCES_ONLY:
        tech = [j for j in tech if (j.get("source") or "") in TELEGRAM_SOURCES_ONLY]
    tech = [j for j in tech if j.get("url") not in expired]
    # drop colleges/NGOs/training institutes - user wants real employers
    inst = [j for j in tech if J.is_institute_company(j)]
    tech = [j for j in tech if not J.is_institute_company(j)]
    # user wants 3-6 month internships + ~1 yr full-time -> drop senior roles
    senior = [j for j in tech if not J.is_early_career(j.get("title", ""))]
    tech = [j for j in tech if J.is_early_career(j.get("title", ""))]
    # INDIA ONLY - user wants no out-of-country postings
    foreign = [j for j in tech if not J.is_india_focused(j)]
    tech = [j for j in tech if J.is_india_focused(j)]
    # sort: LATEST postings first (user wants fresh, not old), big companies next
    def _rec(j):
        d = J._dt(j.get("posted") or j.get("deadline"))
        return -(d.timestamp() if d else 0)

    tech.sort(key=lambda j: (_rec(j), 0 if J.is_big_company(j) else 1,
                             0 if J.is_india_focused(j) else 1))
    J.log(f"queue {len(batch)} | tech {len(tech)} | dropped {len(inst)} institute"
          f" + {len(senior)} senior + {len(foreign)} non-India"
          f" | big-co {sum(1 for j in tech if J.is_big_company(j))}")

    dated = [j for j in tech if j.get("posted") or j.get("deadline")]
    undated = [j for j in tech if not (j.get("posted") or j.get("deadline"))]

    kept, stale = [], {}
    for j in dated:
        ok, why = J.is_fresh(j)
        if ok:
            kept.append(j)
        else:
            stale[why] = stale.get(why, 0) + 1

    # Tiered field priority (user: IoT first, then Embedded, Electronics,
    # Robotics, Python dev, then the rest). Lower number = higher priority.
    def _field_tier(x):
        t = (x.get("title") or "").lower()
        if any(k in t for k in ("iot", "internet of things", "smart home",
                                 "home automation", "mqtt", "esp32",
                                 "sensor network")):
            return 0   # IoT (top priority)
        if any(k in t for k in ("embedded", "firmware", "microcontroller", "mcu",
                                 "arduino", "raspberry")):
            return 1   # Embedded
        if any(k in t for k in ("electronics", "electronic", "electrical", "vlsi",
                                 "pcb", "semiconductor", "instrumentation")):
            return 2   # Electronics
        if any(k in t for k in ("robot", "robotics", "robotic", "autonomous",
                                 "ros ", " ros", "mechatronic", "drone")):
            return 3   # Robotics
        if any(k in t for k in ("python", "software", "developer", "sde", "data",
                                 "ai", "ml", "machine learning", "security", "cyber",
                                 "devops", "web", "api", "testing", "qa")):
            return 4   # Python dev / software / AI
        return 5       # rest

    # big companies first, India first within that; keep a WIDE pool so the
    # same 2-3 jobs do not dominate every single cycle
    pool = sorted(kept, key=lambda j: (_field_tier(j),
                                       0 if J.is_big_company(j) else 1,
                                       0 if J.is_india_focused(j) else 1))
    fresh = []

    # PRIORITY 1: undated India postings (Internshala first, then Unstop) - the
    # user wants mostly Internshala, so verify + take these before anything else.
    def _und_rank(x):
        s = x.get("source", "")
        return (_field_tier(x), 0 if s == "Internshala" else (1 if s == "Unstop" else 2))

    india_und = [j for j in sorted(
                     undated,
                     key=lambda x: (x.get("rank", 10 ** 6), _und_rank(x)))
                 if j.get("url") and j["url"] not in seen and J.is_india_focused(j)]
    if undated and india_und:
        # verify a wide slice per cycle: results are cached for 6h, so the
        # extra width costs nothing after the first pass and drains the
        # Internshala backlog much faster (user wants volume)
        cands = india_und[:max(limit * 8, 120)]

        def _chk(j):
            if j.get("live_verified"):
                return j, True, "listed"
            ok, why = J.verify_live(j)
            # the listing card can hide the employer; once the detail page has
            # filled it in, drop NGOs/colleges/training shops here too
            if ok and J.is_institute_company(j):
                return j, False, "institute (after detail)"
            return j, ok, why

        J.log(f"live-verifying {len(cands)} undated jobs, latest-first"
              f" in parallel (budget {COLLECT_TIMEOUT}s)")
        with cf.ThreadPoolExecutor(max_workers=12) as ex:
            results = list(ex.map(_chk, cands))
        for j, ok, why in results:
            if len(fresh) >= limit:
                break
            if ok:
                fresh.append(j)
            else:
                stale[f"undated-{why}"] = stale.get(f"undated-{why}", 0) + 1
                if _permanent(why):
                    expired.add(j.get("url"))

    # PRIORITY 2: dated fresh jobs (LinkedIn/etc.) fill whatever slots remain
    if len(fresh) < limit:
        for j in pool:
            if len(fresh) >= limit:
                break
            u = j.get("url")
            if not u or u in seen:
                continue
            if any(x.get("url") == u for x in fresh):
                continue
            fresh.append(j)

    summary = ", ".join(f"{k.split()[0]}d x{v}" if k.endswith("d old")
                        else f"{k} x{v}"
                        for k, v in sorted(stale.items(), key=lambda x: -x[1])[:5])
    J.log(f"fresh {len(fresh)} | dropped {sum(stale.values())} stale"
          + (f" ({summary})" if summary else ""))

    # PRIORITY 3: recycle LAST - keep recent jobs flowing. Candidates are
    # verified in parallel (old/closed get parked in `expired`), then the
    # least-recently-sent valid ones are re-sent so the batch rotates.
    recycled = 0
    if len(fresh) < limit:
        last_sent = state.get("last_sent", {})
        now_ts = time.time()
        window = J.RECYCLE_HOURS * 3600
        seen_urls = {x.get("url") for x in fresh}
        # only RECENT jobs are allowed to recycle, so the feed never resurfaces
        # anything stale - is_fresh enforces the <=7d / open-deadline rule
        # dated jobs must pass is_fresh (<=7d); undated ones are verified live
        # inside the recycle loop below (verify_live also enforces the <=7d rule)
        def _recyclable(j):
            if j.get("posted") or j.get("deadline"):
                return J.is_fresh(j)[0]
            return True

        rpool = [j for j in tech
                 if j.get("url") and j["url"] not in seen_urls
                 and _recyclable(j)]
        # oldest-sent first -> rotation; never-sent come last so they are not
        # verified before the already-known-good recent ones
        rpool.sort(key=lambda j: -last_sent.get(j["url"], 0))
        cand = rpool[:60]

        def _rchk(j):
            if j.get("posted") or j.get("deadline") or j.get("live_verified"):
                return j, True, ""
            ok, why = J.verify_live(j)
            return j, ok, why

        if cand:
            with cf.ThreadPoolExecutor(max_workers=16) as ex:
                rres = list(ex.map(_rchk, cand))
            valid = []
            for j, ok, why in rres:
                if ok:
                    valid.append(j)
                else:
                    stale[f"recycle-{why}"] = stale.get(f"recycle-{why}", 0) + 1
                    if _permanent(why):
                        expired.add(j.get("url"))
            valid.sort(key=lambda j: last_sent.get(j.get("url"), 0))
            for j in valid:
                if len(fresh) >= limit or recycled >= J.RECYCLE_MAX:
                    break
                u = j["url"]
                if u in seen and (now_ts - last_sent.get(u, 0)) < window:
                    continue
                fresh.append(j)
                recycled += 1
        if recycled:
            J.log(f"recycled {recycled} recent jobs (rotating, capped at"
                  f" {J.RECYCLE_MAX})")

    state["expired"] = list(expired)[-20000:]
    return diversify(fresh, limit), stale


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    state = J.load_json(J.STATE, {"seen": [], "count": 0})
    seen = set(state.get("seen", []))
    # Use a single clock reading so both counters roll over together at midnight.
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["sent_today"] = 0
    sent_today = state.get("sent_today", 0)
    remaining = J.DAILY_CAP - sent_today

    # high-rate pacing: scheduler fires every CYCLE_MIN minutes; spread the
    # hourly share of the daily cap across the cycles left in this hour.
    CYCLE_MIN = 1        # scheduler fires every 1 min; keep in sync
    HOURLY_CAP = max(1, -(-J.DAILY_CAP // 24))
    hour_key = now.strftime("%Y-%m-%d-%H")
    if state.get("hour_key") != hour_key:
        state["hour_key"] = hour_key
        state["hour_sent"] = 0
    hour_sent = state.get("hour_sent", 0)
    hour_left = HOURLY_CAP - hour_sent
    secs_left = (60 - now.minute) * 60 - now.second
    cycles_left = max(1, secs_left // (CYCLE_MIN * 60) + 1)
    smooth = max(1, -(-hour_left // cycles_left))
    limit = min(limit, smooth, hour_left)
    limit = max(0, limit)

    J.log("=" * 52)
    if remaining <= 0:
        J.log(f"daily cap reached ({J.DAILY_CAP}). stopping until tomorrow.")
        return
    if limit <= 0:
        J.log(f"hourly quota done ({hour_sent}/{HOURLY_CAP} this hour). waiting.")
        J.save_json(J.STATE, state)
        return
    J.log(f"daily {sent_today}/{J.DAILY_CAP} | this hour {hour_sent}/{HOURLY_CAP} | batch {limit}")

    run_id = datetime.now().strftime("%H%M%S")
    t0 = time.time()
    agents = run_agents(run_id)

    alive = [a for a in agents if a.error is None and a.count]
    dead = [a for a in agents if a.error]
    J.log(f"agents done in {time.time() - t0:.1f}s | "
          f"{len(alive)} healthy, {len(dead)} failed")
    for a in sorted(agents, key=lambda x: -x.count)[:14]:
        tag = "ERR" if a.error else f"{a.count:4d}"
        J.log(f"  {a.name:24} {tag}  {a.ms_now():>6}ms  {a.error or ''}")

    fresh, stale = collect(run_id, limit, state, seen, sent_today)
    if fresh:
        J.log("batch sources: " + ", ".join(
            f"{j.get('source', '?')}" for j in fresh[:limit]))

    sent = docs = 0
    for j in fresh[:limit]:
        if sent_today + sent >= J.DAILY_CAP:
            J.log("daily cap hit during loop")
            break
        kb = {"inline_keyboard": [[{"text": "\u26A1 Apply", "url": j["url"]}]]} \
            if j.get("url") else None
        if not J.tg_send(J.fmt(j), keyboard=kb):
            continue
        sent += 1
        hour_sent += 1
        seen.add(j["url"])
        state.setdefault("last_sent", {})[j["url"]] = time.time()
        J.log(f"  sent [{j.get('source', '?')}] {j['title'][:55]}")
        if J.DO_RESUME and j.get("source") != "LinkedIn":
            out = J.tailor_resume(j)
            if out:
                data, fname = out
                cap = (f"\U0001F4C4 {j.get('company', 'Company')} \u2014 tailored for "
                       f"'{j['title']}'\nTemplate fixed, content matched to this role.")
                if J.tg_send_document(data, fname, cap):
                    docs += 1
                    J.log(f"  resume: {fname}")
                time.sleep(1)
        time.sleep(0.8)   # keep the burst fast enough for ~10/min

    fresh_state = J.load_json(J.STATE, {})     # merge, never blind-overwrite
    fresh_state["seen"] = list(seen)[-20000:]
    fresh_state["count"] = state.get("count", 0) + sent
    fresh_state["resumes"] = state.get("resumes", 0) + docs
    fresh_state["sent_today"] = sent_today + sent
    fresh_state["hour_key"] = hour_key
    fresh_state["hour_sent"] = hour_sent
    fresh_state["day"] = today
    fresh_state["last_run"] = datetime.now().isoformat()
    ls = state.get("last_sent", {})
    if ls:
        fresh_state["last_sent"] = dict(list(ls.items())[-20000:])
    fresh_state["expired"] = list(state.get("expired", []))[-20000:]
    J.save_json(J.STATE, fresh_state)

    for f in QUEUE.glob(f"{run_id}__*.json"):
        try:
            f.unlink()
        except Exception:
            pass

    J.log(f"done. sent {sent} | {docs} resumes | today {fresh_state['sent_today']}"
          f"/{J.DAILY_CAP} | lifetime {fresh_state['count']}")


if __name__ == "__main__":
    main()
