import json, re, time, sys, html, os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

import config as C
import resume_tailor

try:
    import pdf_tailor
except Exception:
    pdf_tailor = None

BASE = Path(__file__).parent
CONFIG = C.TELEGRAM_LEGACY_CONFIG  # gitignored optional fallback; prefer env vars
# volatile state lives in DATA_DIR (env-configurable, outside git / OneDrive sync)
DATA_DIR = C.DATA_DIR
STATE = DATA_DIR / "state.json"
PROFILE = C.PROFILE_FILE
RESUME_PDF = C.resolve_resume()  # None unless RESUME_PDF_PATH is configured

H = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-IN,en;q=0.9",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
}

KEYWORDS = [
    # Resume-matched (Abhishek_Kumar_Classic): Python/Software/Backend/Flask + IoT/Embedded
    "python developer", "python intern", "software engineer", "software developer",
    "backend developer", "flask developer", "junior software engineer",
    "graduate engineer trainee", "entry level software", "fresher software engineer",
    "ai ml intern", "machine learning intern", "automation engineer",
    "iot developer", "iot engineer", "embedded systems intern", "embedded engineer",
    "internet of things", "mqtt", "esp32", "arduino", "electronics intern",
    "python fresher", "software intern", "trainee software",
]
DO_RESUME = False  # high-rate mode: skip PDFs so 10/min is reachable (set True to re-enable)

# ---- Apply button -> short id so callback_data stays under Telegram's 64 byte cap ----
APPLYQ = DATA_DIR / "apply_queue.json"
APPLYQ_MAX = 300


def register_apply(url, job=None):
    """Store the portal URL, return a short callback_data token for the Apply button."""
    try:
        q = json.loads(APPLYQ.read_text(encoding="utf-8")) if APPLYQ.exists() else {}
    except Exception:
        q = {}
    if not isinstance(q, dict):
        q = {}
    q[url] = {
        "title": (job or {}).get("title", ""),
        "company": (job or {}).get("company", ""),
    }
    if len(q) > APPLYQ_MAX:
        for k in list(q)[:-APPLYQ_MAX]:
            q.pop(k, None)
    try:
        APPLYQ.write_text(json.dumps(q, indent=2), encoding="utf-8")
    except Exception:
        pass
    # callback_data must be <=64 bytes: use a short hash of the url
    import hashlib
    return "a" + hashlib.sha1(url.encode()).hexdigest()[:14]


def resolve_apply(token):
    """callback_data token -> original portal URL (hash scan of the queue)."""
    if not token:
        return None
    t = str(token).lstrip("a")
    try:
        q = json.loads(APPLYQ.read_text(encoding="utf-8")) if APPLYQ.exists() else {}
    except Exception:
        return None
    import hashlib
    for url in (q if isinstance(q, dict) else {}):
        if hashlib.sha1(url.encode()).hexdigest()[:14] == t:
            return url
    return None

# ---- quality gate: only roles that actually match this candidate ----
TECH_ROLE_WORDS = [
    "embedded", "firmware", "iot", "hardware", "electronics", "python",
    "developer", "software engineer", "software developer", "full stack",
    "backend", "automation", "ai", "ml", "machine learning", "data",
    "devops", "security", "systems engineer", "robotics", "c++",
    "technical", "test engineer", "r&d", "sde", "sdet", "software",
    "testing", "qa", "engineer", "engineering", "cloud", "sre", "sql",
    "nlp", "cyber", "osint", "network", "flask", "mqtt", "edge", "script",
]
# marketing / generic / non-tech roles we do NOT want
BLOCK_WORDS = [
    "marketing", "sales", "business development", "content", "social media",
    "influencer", "seo", "community manager", "video editing", "graphic design",
    "customer support", "telesales", "bpo", "voice process", "data entry",
    "presales", "recruiter", "hr intern", "teacher", "tutor", "counselor",
    "chef", "cook", "delivery", "driver", "warehouse", "store",
    "graphic designer", "ui designer", "ux designer", "video editor", "content writer",
    "manager", "partnership", "account manager",
    "mechanical", "civil", "chemical", "technical support",
    "talent acquisition", "brand", "accountant", "customer success", "hr ",
    "event", "finance", "operations", "supply chain", "procurement",
    "ios developer", "android developer", "mobile developer", "web3",
    "solidity", "wordpress", "php", "ruby", "c#", ".net",
    "industrialization", "manufacturing", "production engineer",
    "developer relations", "devrel", "developer advocate", "site reliability",
    "technical writer", "salesforce admin",
    "sharepoint", " art ", "art intern", "art development", " artist", "clinical",
    "therapist", " medical",
    "service desk", "help desk", "co-founder", "ceo", "evaluator",
    "labeling", "annotator", "curator", "fashion", "music",
    # sales / HR / admin / outreach noise
    "human resource", "telecaller", "admin assistant",
    "administrative", "outreach", "political", "founder",
    "autocad", "go-to-market", "gtm", "campus ambassador", "volunteer", "field sales",
]
DAILY_CAP = C.TELEGRAM_DAILY_CAP  # TELEGRAM_DAILY_CAP env, default 200
# Resume-matched gate for source APIs (Abhishek_Kumar_Classic).
# Widened from IoT-only so Python/Software/Backend/AI-ML fresher roles survive.
IND_KEYWORDS = [
    "python", "flask", "django", "backend", "software", "developer",
    "software engineer", "full stack", "web developer", "api", "sql",
    "automation", "ai", "ml", "machine learning", "data", "nlp",
    "iot", "internet of things", "smart home", "home automation",
    "mqtt", "esp32", "arduino", "sensor network", "embedded", "firmware",
    "robotics", "electronics", "placement", "campus", "fresher",
    "intern", "internship", "graduate engineer", "trainee", "entry level",
]

JOIN_EXP_KEYWORDS = [
    "fresher", "entry level", "junior", "associate", "trainee", "graduate",
    "0-1 year", "0-1 yrs", "0-2 year", "0-2 yrs", "1-2 year", "1-2 yrs",
    "1-3 year", "1-3 yrs", "6 month", "6 months", "1 year", "2 year", "2 years",
    "3 year", "3 years", "5 year", "5 years", "immediate", "immediately", "asap",
    "urgent hiring", "early career", "recent graduate",
]

FREE_LONG_KEYWORDS = [
    "free", "no fee", "no fees", "zero fee", "0 fee", "free of cost", "no cost", "zero cost",
    "6 month", "6 months", "1 year", "1-year", "2 year", "2 years", "long term",
    "lifetime access", "lifetime", "permanent", "full time", "full-time",
    "project based long", "certification free", "govt internship", "government internship",
]

PAID_HINTS = ["paid", "stipend", "salary", "lpa", "ctc", "package", "₹", "$", "rs ", "inr"]

# ---- freshness gate: never send stale or closed postings ----
# Freshness: user complained about 2-3 WEEK old jobs. 3-day window kills those
# while keeping real supply (original "3 din jada se" request). MAX_AGE_LIVE
# lowered from 30 -> 7 so a live deadline can no longer resurrect 2-3 week olds.
MAX_AGE_DAYS = 30          # widened
MAX_AGE_LIVE = 30          # widened
POST_MAX_AGE_DAYS = 30      # widened
                           # it drops the 12th and adds the 16th (auto-rolls)
DEADLINE_GRACE_H = 6       # treat a deadline inside this window as still closing
RECYCLE_HOURS = 0          # (unused while RECYCLE_MAX = 0)
RECYCLE_MAX = 0            # NO repeats - only freshly posted jobs


def _dt(v):
    """Best-effort parse of the many date shapes these APIs return -> datetime."""
    from datetime import datetime as _D, timezone as _Z
    if not v:
        return None
    if isinstance(v, (int, float)):                      # unix epoch
        try:
            return _D.fromtimestamp(v, tz=_Z.utc)
        except Exception:
            return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S GMT%z",
                "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
                "%a, %d %b %Y %H:%M:%S %z", "%d %b %Y",
                "%B %d, %Y", "%b %d, %Y"):
        try:
            d = _D.strptime(s.replace("Z", "+0000"), fmt)
            return d if d.tzinfo else d.replace(tzinfo=_Z.utc)
        except Exception:
            continue
    try:                                                   # epoch as string
        return _D.fromtimestamp(int(s), tz=_Z.utc)
    except Exception:
        return None


def _rel_iso(s):
    """Parse relative dates ('today','8 days','about 1 year') -> ISO string."""
    from datetime import datetime as _D, timezone as _Z
    if not s:
        return None
    t = str(s).lower().strip()
    if t in ("today", "just posted", "new", "just now"):
        return _D.now(_Z.utc).isoformat()
    if t == "yesterday":
        return (_D.now(_Z.utc) - timedelta(days=1)).isoformat()
    for junk in ("about ", "over ", "almost ", "more than ", "less than ", "~"):
        t = t.replace(junk, "")
    t = t.strip()
    m = re.match(r"(\d+)\s*\+?\s*(minute|hour|day|week|month|year)s?", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    mult = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7,
            "month": 30, "year": 365}[unit]
    return (_D.now(_Z.utc) - timedelta(days=n * mult)).isoformat()


def is_fresh(j):
    """Return (True, '') if the posting looks open and recent, else (False, reason)."""
    from datetime import datetime as _D, timezone as _Z
    now = _D.now(_Z.utc)

    # 1) explicit "applications closed" flag (Unstop sets this)
    if j.get("closed") is True:
        return False, "closed flag"

    # 2) application deadline already passed
    dl = _dt(j.get("deadline"))
    if dl:
        if dl < now:
            return False, "deadline passed"
        if dl < now + timedelta(hours=DEADLINE_GRACE_H):
            return False, "closing now"          # will be gone before they apply

    # 3) posted too long ago
    #    A live deadline overrides the age limit: an older posting that is still
    #    open for 3 more weeks is worth applying to.
    posted = _dt(j.get("posted"))
    if posted:
        age = (now - posted).days
        limit = MAX_AGE_LIVE if (dl and dl > now) else MAX_AGE_DAYS
        if age > limit:
            return False, f"{age}d old"

    # 4) no date info at all - trust the source only if it is a live listing
    if not posted and not dl:
        if j.get("undated_ok") is False:
            return False, "no date, not verified live"
    return True, ""


# markers that mean the posting is shut even though the URL still resolves
CLOSED_MARKERS = (
    "no longer accepting", "no longer available", "applications are closed",
    "application has closed", "this job is closed", "job is no longer",
    "position has been filled", "we have filled", "posting has expired",
    "expired job", "job closed", "applications closed", "not accepting",
    "this internship is no longer", "internship has ended",
)


# ---- verify result cache ---------------------------------------------------
# Internshala cards carry no date, so every candidate is opened live. The
# answer (open/closed + real posted date + description) is cached for 6h so a
# fast cycle never re-downloads a page it already judged.
_VDATE_CACHE = DATA_DIR / "verify_dates.json"
_VDATE_TTL = 6 * 3600


def _vcache_get(url):
    c = load_json(_VDATE_CACHE, {})
    e = c.get(url)
    if e and time.time() - float(e.get("t", 0)) < _VDATE_TTL:
        return e
    return None


def _vcache_set(url, ok, why, job):
    c = load_json(_VDATE_CACHE, {})
    if len(c) > 30000:
        for k in sorted(c, key=lambda x: c[x].get("t", 0))[:6000]:
            c.pop(k, None)
    c[url] = {"t": time.time(), "ok": bool(ok), "why": str(why)[:60],
              "posted": job.get("posted", ""), "deadline": job.get("deadline", ""),
              "desc": job.get("desc", ""), "company": job.get("company", "")}
    save_json(_VDATE_CACHE, c)


def verify_live(j, timeout=12):
    """Cached wrapper around the live page check."""
    url = j.get("url") or ""
    if not url:
        return False, "no url"
    c = _vcache_get(url)
    if c is not None:
        for k in ("posted", "deadline", "desc", "company"):
            if c.get(k) and not j.get(k):
                j[k] = c[k]
        return c.get("ok", False), c.get("why", "")
    ok, why = _verify_live_net(j, timeout)
    if why != "no url":
        _vcache_set(url, ok, why, j)
    return ok, why


def _verify_live_net(j, timeout=12):
    """Confirm the apply page is actually open. Only used for undated listings."""
    url = j.get("url") or ""
    if not url:
        return False, "no url"
    try:
        r = requests.get(url, headers=H, timeout=timeout, allow_redirects=True)
    except Exception as e:
        return False, f"fetch failed {type(e).__name__}"
    if r.status_code >= 400:
        return False, f"http {r.status_code}"
    body = r.text or ""
    low = body.lower()
    for mk in CLOSED_MARKERS:
        if mk in low:
            return False, f"closed marker: {mk}"
    # Internshala detail page carries JSON-LD with the real posted date + apply-by
    dp = re.search(r'"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2})', body)
    vt = re.search(r'"validThrough"\s*:\s*"(\d{4}-\d{2}-\d{2})', body)
    if dp:
        d = dp.group(1)
        j["posted"] = d
        try:
            age = (datetime.now() - datetime.strptime(d, "%Y-%m-%d")).days
            if age > POST_MAX_AGE_DAYS:
                return False, f"posted {age}d ago"
            if age < 0:
                return False, "bad date"
        except Exception:
            pass
    else:
        # many Internshala pages carry no JSON-LD datePosted - only a visible
        # "Posted 2 days ago / 3 weeks ago" label. Parse that or reject.
        mm = re.search(
            r'posted\s+([a-z0-9]+)\s*(minute|hour|day|week|month)s?\s+ago', low)
        if mm:
            num, unit = mm.group(1), mm.group(2)
            n = 0 if num in ("few", "a", "an") else (int(num) if num.isdigit() else 0)
            days = {"minute": 0, "hour": 0, "day": n,
                    "week": n * 7, "month": n * 30}[unit]
            if days > POST_MAX_AGE_DAYS:
                return False, f"posted {days}d ago"
            j["posted"] = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        elif "posted today" in low or "just now" in low:
            j["posted"] = datetime.now().strftime("%Y-%m-%d")
        else:
            return False, "no date"
    if vt:
        try:
            if datetime.strptime(vt.group(1), "%Y-%m-%d").date() < datetime.now().date():
                return False, "deadline passed"
        except Exception:
            pass
        j["deadline"] = vt.group(1)
    # pull the real "About the job/internship" text so the Telegram card
    # carries the actual role details, not just the headline
    if not j.get("desc"):
        d = _is_desc(body)
        if d:
            j["desc"] = d
    # listing cards sometimes omit the company; the detail page always has it,
    # and the institute/NGO filter needs it to work
    if not j.get("company"):
        cm = re.search(
            r'"hiringOrganization"[\s\S]{0,300}?"name"\s*:\s*"([^"]+)"', body)
        if cm:
            j["company"] = html.unescape(clean(cm.group(1)))
    return True, ""


log_path = DATA_DIR / "jobfeed_log.txt"


def log(msg):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    # the Windows console is cp1252 and cannot encode the emoji we put in job
    # cards - never let a print statement abort a send loop
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "ascii"
        print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)
    except Exception:
        pass
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(p, data):
    Path(p).write_text(json.dumps(data, indent=2), encoding="utf-8")


def clean(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", str(s or ""))).strip()


def _is_desc(body):
    """Readable 'About the job / internship' text from an Internshala detail
    page - JSON-LD carries the full body, the meta description is the fallback.
    """
    if not body:
        return ""
    m = re.search(r'"@type"\s*:\s*"JobPosting"[\s\S]{0,6000}?"description"'
                  r'\s*:\s*"((?:[^"\\]|\\.)*)"', body)
    if not m:
        m = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"', body)
    if m:
        raw = m.group(1)
        try:
            raw = json.loads('"' + raw + '"')
        except Exception:
            pass
        t = clean(re.sub(r"<br\s*/?>|\n|\\n", " ", raw))
        t = re.sub(r"^About the (job|internship)\s*:\s*", "", t).strip(" :-")
        if len(t) >= 40:
            return t
    m = re.search(r'<meta[^>]+name="description"\s+content="([^"]+)"', body)
    if m:
        return clean(html.unescape(m.group(1)))
    return ""


# ---------- sources ----------

def src_linkedin():
    import concurrent.futures as cf

    # always cover the freshest top results, then rotate a deeper window so
    # successive cycles surface NEW India postings instead of the same page.
    li_page = DATA_DIR / "linkedin_page.json"
    try:
        base = int(load_json(li_page, {}).get("start", 50))
    except Exception:
        base = 50
    starts = [0, 25]
    if base not in starts:
        starts.append(base)

    def one(task):
        kw, start = task
        url = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
               f"?keywords={kw}&location=India&start={start}")
        try:
            r = requests.get(url, headers={**H, "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"},
                             timeout=15)
        except Exception:
            return []
        rows = []
        for b in re.split(r"<li>", r.text):
            if "base-card" not in b and "base-search-card" not in b:
                continue
            t = re.search(r'base-search-card__title[^>]*>\s*([^<]+)', b)
            c = re.search(r'base-search-card__subtitle[^>]*>(.*?)</h4>', b, re.S)
            l = re.search(r'job-search-card__location[^>]*>\s*([^<]+)', b)
            u = re.search(r'href="([^"]*jobs/view/[^"]+)"', b)
            dtm = re.search(r'<time[^>]*datetime="([0-9-]{8,10})"', b)
            if not t:
                continue
            rows.append({
                "title": clean(t.group(1)),
                "company": clean(c.group(1)) if c else "",
                "location": clean(l.group(1)) if l else "India",
                "url": u.group(1).split("?")[0] if u else "",
                "source": "LinkedIn",
                "posted": dtm.group(1) if dtm else "",
                "undated_ok": False if not dtm else True,
            })
        return rows

    tasks = [(kw, s) for kw in KEYWORDS for s in starts]
    out, seen = [], set()
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for rows in ex.map(one, tasks):
            for j in rows:
                u = j.get("url", "")
                if u and u in seen:
                    continue
                if u:
                    seen.add(u)
                out.append(j)

    # advance the rotating deep window for the next run (LinkedIn caps ~1000)
    nxt = base + 50
    if nxt > 950:
        nxt = 50
    try:
        save_json(li_page, {"start": nxt})
    except Exception:
        pass
    return out


def src_shine():
    out = []
    seen_urls = set()
    queries = [
        'python-developer-jobs', 'python-fresher-jobs',
        'software-developer-jobs', 'data-analyst-jobs', 'ai-jobs',
        'embedded-jobs', 'iot-jobs', 'robotics-jobs', 'electronics-jobs',
    ]
    for q in queries:
        try:
            r = requests.get(f'https://www.shine.com/job-search/{q}', headers=H, timeout=25)
            html = r.text
        except Exception:
            continue
        for m in re.finditer(r'itemProp="url" content="([^"]+)"', html):
            url = m.group(1)
            if not url.startswith('http') or url in seen_urls: continue
            seen_urls.add(url)
            try:
                rd = requests.get(url, headers=H, timeout=18)
                b = rd.text
            except Exception: continue
            t = re.search(r'<h1[^>]*>(.*?)</h1>', b, re.S)
            if not t: continue
            c = re.search(r'companyName"\s*:\s*"([^"]+)"', b) or re.search(r'class="company-name"[^>]*>(.*?)<', b, re.S)
            l = re.search(r'jobLocation"\s*:\s*"([^"]+)"', b)
            pd = re.search(r'postedOn"\s*:\s*"([^"]+)"', b) or re.search(r'"datePosted"\s*:\s*"([0-9-]+)"', b)
            vd = re.search(r'"validThrough"\s*:\s*"([0-9-]+)"', b)
            out.append({
                'title': clean(re.sub(r'<[^>]+>', ' ', t.group(1))),
                'company': clean(c.group(1)) if c else '',
                'location': clean(l.group(1)) if l else 'India',
                'url': url,
                'source': 'Shine',
                'posted': pd.group(1)[:10] if pd else '',
                'deadline': vd.group(1)[:10] if vd else '',
                'desc': '',
                'undated_ok': False if not pd else True,
            })
            if len(out) >= 40: break
        if len(out) >= 40: break
    return out


def src_arbeitnow():
    # three views of the same board so we see the whole list, not just page 1
    rows = []
    for tag in ("", "?tag=internship", "?tag=engineering"):
        try:
            r = requests.get("https://www.arbeitnow.com/api/job-board-api" + tag,
                             headers=H, timeout=25)
            payload = r.json()
            rows += (payload.get("data", []) if isinstance(payload, dict) else payload) or []
        except Exception:
            continue
    dedup, out = set(), []
    for j in rows:
        if not isinstance(j, dict):
            continue
        u = j.get("url", "")
        if u in dedup:
            continue
        dedup.add(u)
        tags = " ".join(j.get("tags", []) or [])
        t = (j.get("title") or "")
        blob = (t + " " + tags).lower()
        if not any(k in blob for k in IND_KEYWORDS):
            continue
        out.append({
            "title": clean(t),
            "company": clean(j.get("company_name")),
            "location": clean(j.get("location")),
            "url": j.get("url", ""),
            "source": "Arbeitnow",
            "desc": clean(j.get("description", ""))[:300],
            "posted": j.get("created_at"),
        })
    return out


def src_remoteok():
    r = requests.get("https://remoteok.com/api", headers=H, timeout=25)
    out = []
    for j in r.json()[1:]:
        tags = " ".join(j.get("tags", []) or [])
        t = j.get("position", "")
        blob = (t + " " + tags).lower()
        if not any(k in blob for k in IND_KEYWORDS):
            continue
        desc = re.sub(r"<[^>]+>", " ", j.get("description", "") or "")
        out.append({
            "title": clean(t),
            "company": clean(j.get("company")),
            "location": clean(j.get("location")),
            "url": j.get("url", ""),
            "source": "RemoteOK",
            "desc": clean(desc)[:300],
            "posted": j.get("date"),
        })
    return out


def src_json_api(name, url, tagfilter=None):
    out = []
    try:
        r = requests.get(url, headers=H, timeout=25)
        data = r.json()
    except Exception as e:
        log(f"  {name} failed: {type(e).__name__}")
        return out
    items = data if isinstance(data, list) else data.get("jobs", data.get("data", []))
    for j in items:
        tags = " ".join(j.get("tags", []) or [])
        t = j.get("title") or j.get("position") or j.get("jobTitle") or ""
        loc = j.get("candidate_required_location") or j.get("location") or ""
        blob = (str(t) + " " + tags).lower()
        if tagfilter and not any(k in blob for k in IND_KEYWORDS):
            continue
        out.append({
            "title": clean(t),
            "company": clean(j.get("company") or j.get("company_name") or ""),
            "location": clean(loc),
            "url": j.get("url") or j.get("apply_url") or j.get("job_url") or "",
            "source": name,
        })
    return out


def src_rss(name, feed, loc="Remote"):
    """Generic RSS/Atom job feed. pubDate is always present, so freshness is exact."""
    out, seen = [], set()
    try:
        r = requests.get(feed, headers=H, timeout=25)
    except Exception:
        return out
    if "<item" not in r.text:
        return out
    for item in re.findall(r"<item[^>]*>(.*?)</item>", r.text, re.S):
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", item, re.S)
        l = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", item, re.S)
        d = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
        desc = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", item, re.S)
        if not (t and l):
            continue
        link = clean(l.group(1))
        if not link.startswith("http") or link in seen:
            continue
        seen.add(link)
        body = clean(re.sub(r"<[^>]+>", " ", desc.group(1))) if desc else ""
        title = clean(t.group(1))
        company = ""
        cm = re.search(r"at\s+([A-Z][\w&.\- ]{2,40})\s*(?:$|\||\-)", title)
        if cm:
            company = cm.group(1).strip()
            title = clean(re.sub(r"\s+at\s+[A-Z][\w&.\- ]{2,40}\s*$", "", title))
        out.append({
            "title": title,
            "company": company,
            "location": loc,
            "url": link,
            "source": name,
            "desc": body[:250],
            "posted": clean(d.group(1)) if d else "",
        })
    return out


def src_devitjobs_rss():
    """DevITJobs RSS feeds. The old .uk host is dead; .com serves the live feed."""
    out = []
    seen = set()
    for feed in ("https://www.devitjobs.com/rss/jobs-internship.rss",
                 "https://www.devitjobs.com/rss/latest-jobs.rss",
                 "https://www.devitjobs.com/rss/jobs-graduate.rss"):
        try:
            r = requests.get(feed, headers=H, timeout=25)
        except Exception:
            continue
        if "<item>" not in r.text:
            continue
        for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
            t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", item, re.S)
            l = re.search(r"<link>(.*?)</link>", item, re.S)
            d = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
            if not (t and l):
                continue
            link = clean(l.group(1))
            if not link or link in seen:
                continue
            seen.add(link)
            out.append({
                "title": clean(t.group(1)),
                "company": "",
                "location": "UK/Remote",
                "url": link,
                "source": "DevITJobs",
                "posted": clean(d.group(1)) if d else "",
            })
    return out


def src_unstop():
    """Unstop official public opportunity API - no login. Rotates pages each run
    so every minute surfaces different/new companies (10k internships, 2000 pages)."""
    out = []
    # rotate a 4-page window so successive runs crawl new territory
    try:
        start_page = int(load_json(STATE, {}).get("unstop_page", 1))
    except Exception:
        start_page = 1
    pages = [start_page + i for i in range(4)]
    for page in pages:
        url = ("https://unstop.com/api/public/opportunity/search-result"
               f"?opportunity=internships&page={page}&per_page=20")
        try:
            r = requests.get(url, headers=H, timeout=25)
            payload = r.json()
        except Exception:
            continue
        rows = (payload.get("data") or {}).get("data") or []
        for h in rows:
            if not isinstance(h, dict):
                continue
            title = clean(h.get("title"))
            org = h.get("organisation") or {}
            company = clean(org.get("name")) if isinstance(org, dict) else ""
            slug = h.get("public_url") or h.get("seo_url") or ""
            link = f"https://unstop.com/{slug}" if slug and not str(slug).startswith("http") else slug
            details = h.get("details")
            desc = ""
            if isinstance(details, str) and details.strip():
                desc = clean(details)[:260]
            elif isinstance(details, dict):
                st = details.get("stipend")
                sv = clean(st.get("value")) if isinstance(st, dict) else clean(st)
                if sv:
                    desc = f"Stipend: {sv}"
            blob = " ".join(str(t or "") for t in (h.get("tags") or [])).lower()
            # relaxed
            if not any(k in blob for k in IND_KEYWORDS+"internship job tech software frontend backend data ai ml".split()):
                pass
            # startup / new-company hint
            if isinstance(h.get("tags"), list):
                tags = [clean(t) for t in h["tags"] if t]
                hits = [t for t in tags if t.lower() in ("startup", "start-up", "early stage",
                                                           "newly founded", "founder", "bootstrapped")]
                if hits:
                    desc = (desc + "  " if desc else "") + "Tag: " + ", ".join(hits[:2])
            out.append({
                "title": title,
                "company": company,
                "location": clean(h.get("region")) or "Online",
                "url": link,
                "source": "Unstop",
                "desc": desc,
                "posted": h.get("approved_date"),
                "deadline": h.get("end_date"),
                # regn_open False / status closed means applications are shut
                "closed": (h.get("regn_open") is False
                           or str(h.get("status") or "").lower() in ("closed", "expired")),
                "_page": page,
            })
    # advance window
    try:
        st = load_json(STATE, {})
        st["unstop_page"] = start_page + 4
        if st["unstop_page"] > 400:
            st["unstop_page"] = 1
        save_json(STATE, st)
    except Exception:
        pass
    return out


# ---- Internshala -----------------------------------------------------------
# Category pages AND full-text keyword searches, for BOTH internships and jobs
# (the old crawl only hit /internships/ so every fresher /jobs/ posting was
# invisible to the feed).  The crawl is cached on disk for a few minutes so a
# fast cycle never re-downloads ~60 pages; detail pages are still opened live
# by verify_live for the exact posted date + description.
IS_CACHE = DATA_DIR / "internshala_cache.json"
IS_CACHE_TTL = 420            # re-crawl listings every 7 min

# hardware-flavoured slugs; the same list works for internships and jobs
IS_CATS = (
    "iot", "internet-of-things", "smart-home", "home-automation",
    "mqtt", "esp32", "iot-developer", "embedded", "embedded-systems",
    "firmware", "robotics", "robot", "placement", "campus",
)

# full-text searches catch postings whose wording uses these words even when
# they were filed under an unrelated category (manual-search coverage)
IS_SEARCH = (
    "iot", "internet of things", "iot developer", "iot engineer",
    "smart home", "home automation", "mqtt", "esp32",
    "sensor network", "iot internship", "iot fresher",
    "embedded", "embedded systems", "firmware", "robotics",
    "placement", "campus drive", "fresher",
)


def _is_urls():
    urls = []
    for kw in IS_CATS:
        # Internshala's ?page= returns identical content, so one page per
        # category is the whole harvest - union them all for max coverage.
        urls.append(f"https://internshala.com/internships/{kw}-internship/")
        urls.append(f"https://internshala.com/jobs/{kw}-jobs")
    for kw in IS_SEARCH:
        slugw = kw.replace(" ", "-")
        urls.append(f"https://internshala.com/internships/keywords-{slugw}")
        urls.append(f"https://internshala.com/jobs/keywords-{slugw}")
    return urls


def _is_card(chunk):
    """Parse one individual_internship listing block (job OR internship)."""
    m = re.search(r'href="(/(?:job|internship)/detail/[^"]+)"', chunk)
    if not m:
        m = re.search(r"data-href='(/(?:job|internship)/detail/[^']+)'", chunk)
    if not m:
        return None
    path = m.group(1)
    t = re.search(r'class="job-title-href"[^>]*>(.*?)</a>', chunk, re.S)
    if not t:
        return None
    c = re.search(r'class="company-name">(.*?)</p>', chunk, re.S)
    loc = re.search(r'class="locations".*?<span>(.*?)</span>', chunk, re.S)
    if not loc:
        loc = re.search(r'class="locations"[^>]*>(.*?)</(?:div|p)>', chunk, re.S)
    stp = re.search(r'class="stipend"[^>]*>(.*?)</span>', chunk, re.S)
    if not stp:
        stp = re.search(r'<span class="desktop">\s*(₹[^<]+?)\s*</span>', chunk)
    if not stp:
        stp = re.search(r'(<span class="mobile">[^<]*₹[^<]+)</span>', chunk)
    exp = re.search(r'ic-16-briefcase[^>]*></i>\s*<span>\s*([^<]+?)\s*</span>',
                    chunk)
    about = re.search(r'<div class="about_job">[\s\S]{0,200}?<div class="text">'
                      r"([\s\S]*?)</div>", chunk)
    title = html.unescape(clean(t.group(1)))
    company = html.unescape(clean(c.group(1))) if c else ""
    location = html.unescape(clean(loc.group(1))) if loc else "India"
    location = " | ".join(x.strip() for x in location.split("|") if x.strip())
    money = html.unescape(clean(stp.group(1))) if stp else ""
    return {
        "title": title,
        "company": company,
        "location": location or "India",
        "url": "https://internshala.com" + path,
        "source": "Internshala",
        "stipend": money,
        "experience": html.unescape(clean(exp.group(1))) if exp else "",
        "kind": "job" if path.startswith("/job/") else "internship",
        "desc": html.unescape(clean(about.group(1)))[:300] if about else "",
        # listing page carries no date: must be verified live before send
        "undated_ok": False,
    }


def src_internshala():
    """Internshala listing pages - no login. Internships AND fresher jobs.

    Cards are cached for IS_CACHE_TTL seconds so cycles stay fast; the detail
    page (with the real date + description) is fetched by verify_live.
    """
    cache = load_json(IS_CACHE, {})
    if time.time() - float(cache.get("ts", 0)) < IS_CACHE_TTL and cache.get("items"):
        return cache["items"]

    urls = _is_urls()

    def _fetch(u):
        try:
            r = requests.get(u, headers=H, timeout=12)
            return r.text if r.status_code == 200 else ""
        except Exception:
            return ""

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=20) as ex:
        pages_html = list(ex.map(_fetch, urls))

    out, seen = [], set()
    # page order determines recency rank: category pages first (newest at top),
    # then keyword searches
    for html_txt in pages_html:
        if not html_txt:
            continue
        parts = re.split(r'<div class="container-fluid individual_internship',
                         html_txt)[1:]
        for chunk in parts:
            item = _is_card(chunk)
            if not item or item["url"] in seen:
                continue
            seen.add(item["url"])
            item["rank"] = len(out)
            out.append(item)
    if out:
        save_json(IS_CACHE, {"ts": time.time(), "items": out})
    elif cache.get("items"):
        # keep serving the last good crawl rather than going dark
        return cache["items"]
    return out


def src_internshala_fresh():
    """Internshala sitemaps -> postings edited within POST_MAX_AGE_DAYS.

    The sitemap carries an exact <lastmod> for every ACTIVE listing, so this
    is the fastest site-wide index (one request per sitemap vs 60 pages) and
    it also catches postings filed under categories the crawl never visits.
    Only hardware-worded slugs survive the pre-gate; each survivor's detail
    page is then read live for the real title/company/date/description.
    """
    cache = load_json(DATA_DIR / "is_fresh_cache.json", {})
    if time.time() - float(cache.get("ts", 0)) < 600 and cache.get("items"):
        return cache["items"]

    sitemaps = [
        "https://internshala.com/sitemap-internships.xml",
        "https://internshala.com/sitemap-jobs.xml",
    ]

    def _fetch(u):
        try:
            r = requests.get(u, headers=H, timeout=30)
            return r.text if r.status_code == 200 else ""
        except Exception:
            return ""

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        xmls = list(ex.map(_fetch, sitemaps))

    cut = (datetime.now() - timedelta(days=POST_MAX_AGE_DAYS)).date()
    seen_ids, cands = set(), []
    for xml in xmls:
        for m in re.finditer(
                r"<url>\s*<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", xml):
            loc, lastmod = m.group(1).strip(), m.group(2).strip()
            try:
                d = datetime.strptime(lastmod[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            if d < cut:
                continue
            slug_l = loc.split("/")[-1].lower()
            # pre-gate on field words (word-boundary: a raw substring check
            # lets "bluerose"/"ferrosparx" sneak past on "ros")
            if not any(re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])",
                                 slug_l) for k in SITEMAP_PREGATE):
                continue
            jid = re.search(r"(\d{10,13})$", slug_l) or re.search(r"(\d{10,13})$", loc)
            if jid and jid.group(1) in seen_ids:
                continue
            if jid:
                seen_ids.add(jid.group(1))
            cands.append((loc, d))

    def _detail(item):
        loc, d = item
        url = loc if loc.startswith("http") else "https://internshala.com" + loc
        try:
            r = requests.get(url, headers=H, timeout=12)
            if r.status_code >= 400:
                return None
            body = r.text or ""
        except Exception:
            return None
        if any(mk in body.lower() for mk in CLOSED_MARKERS):
            return None
        h1 = re.search(r"<h1[^>]*>([\s\S]{0,300}?)</h1>", body)
        title = html.unescape(clean(h1.group(1))) if h1 else ""
        if not title:
            og = re.search(r'property="og:title"\s+content="([^"]+)"', body)
            title = html.unescape(clean(og.group(1))) if og else ""
        if not title:
            return None
        loc_m = re.search(r'name="location"\s+content="([^"]+)"', body)
        if not loc_m:
            loc_m = re.search(r'"addressLocality"\s*:\s*"([^"]+)"', body)
        posted = d.isoformat()
        dm = re.search(r'"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2})"', body)
        if dm:
            posted = dm.group(1)
        vt = re.search(r'"validThrough"\s*:\s*"(\d{4}-\d{2}-\d{2})"', body)
        company = re.search(
            r'"hiringOrganization"[\s\S]{0,300}?"name"\s*:\s*"([^"]+)"', body)
        desc = _is_desc(body)
        return {
            "title": title,
            "company": html.unescape(clean(company.group(1))) if company else "",
            "location": html.unescape(clean(loc_m.group(1))) if loc_m else "India",
            "url": url,
            "source": "Internshala",
            "posted": posted,
            "deadline": vt.group(1) if vt else "",
            "desc": desc[:300],
            "kind": "job" if "/job/" in url else "internship",
        }

    items = []
    if cands:
        with ThreadPoolExecutor(max_workers=16) as ex:
            for it in ex.map(_detail, cands):
                if it:
                    items.append(it)
    if not items and cache.get("items"):
        return cache["items"]
    save_json(DATA_DIR / "is_fresh_cache.json",
              {"ts": time.time(), "items": items})
    return items


def src_amazon():
    """Amazon public careers JSON API. Clean structured data + real posted_date.

    https://www.amazon.jobs/en/search.json?base_query=..&loc_query=India
    """
    out, seen = [], set()
    for q in ("software intern", "software engineer", "embedded", "data scientist",
              "devops", "cybersecurity", "machine learning", "software development"):
        try:
            r = requests.get(
                "https://www.amazon.jobs/en/search.json",
                params={"base_query": q, "loc_query": "India",
                        "offset": 0, "result_limit": 20},
                headers=H, timeout=25)
            jobs = r.json().get("jobs") or []
        except Exception:
            continue
        for j in jobs:
            # loc_query is advisory only - the API keeps returning other
            # countries, so enforce India (or remote) ourselves
            cc = str(j.get("country_code") or "").upper()
            loc = clean(j.get("location"))
            is_india = cc == "IN" or loc.upper().startswith("IN,") or "India" in loc
            is_remote = "virtual" in loc.lower() or "remote" in loc.lower()
            if not (is_india or is_remote):
                continue
            path = j.get("job_path") or ""
            if not path:
                continue
            link = "https://www.amazon.jobs" + path if path.startswith("/") else path
            if link in seen:
                continue
            seen.add(link)
            out.append({
                "title": clean(j.get("title")),
                "company": clean(j.get("company_name")) or "Amazon",
                "location": clean(j.get("location")),
                "url": link,
                "source": "Amazon",
                "desc": clean(re.sub(r"<[^>]+>", " ", j.get("description_short") or ""))[:250],
                "posted": j.get("posted_date"),
                "undated_ok": True,
            })
    return out


CITY_WORDS = ("bengaluru", "bangalore", "delhi", "gurugram", "gurgaon", "noida",
              "mumbai", "chennai", "kolkata", "hyderabad", "pune", "nagpur",
              "ahmedabad", "jaipur", "kochi", "indore", "chandigarh", "coimbatore",
              "remote", "india", "hybrid", "onsite")


def src_cutshort():
    """Cutshort - pure tech hiring board. Cards are Next.js; the slug carries
    Title-Locations-Company-<id> which is the only reliable field source."""
    out = []
    try:
        r = requests.get("https://cutshort.io/jobs", headers=H, timeout=25)
    except Exception:
        return out
    blocks = re.findall(
        r'<a[^>]+href="(https://cutshort\.io/job/[^"]+)"[^>]*>(.*?)</a>', r.text, re.S)
    for link, inner in blocks:
        slug = link.split("/job/")[-1]
        parts = slug.split("-")
        if len(parts) < 2:
            continue
        t = re.sub(r"<svg.*?</svg>", " ", inner, flags=re.S)
        t = re.sub(r"<[^>]+>", " ", t)
        words = [w for w in t.split() if w.strip()]
        if len(words) < 2 or len(words) > 12:
            continue
        joined = " ".join(words).lower()
        if joined in ("apply now", "apply", "view job", "see job", "view details"):
            continue                       # the CTA anchor, not the title anchor
        title = " ".join(words).title()
        n = len(words)
        rest = [p for p in parts[n:] if p.lower() not in CITY_WORDS]
        if rest:
            rest = rest[:-1]                      # trailing random id
        company = " ".join(rest) if rest else ""
        out.append({
            "title": title,
            "company": company,
            "location": "India",
            "url": link,
            "source": "Cutshort",
            "desc": "",
            "undated_ok": False,
        })
    # dedupe by link, same title repeated in several anchors per card
    uniq, seen = [], set()
    for j in out:
        k = j["url"] + "|" + j["title"][:40]
        if k not in seen:
            seen.add(k)
            uniq.append(j)
    return uniq


# ---------- new live sources (added 2026-10) ----------

# role first if it contains a tech word, else second field; split on | and dashes
_HN_SPLIT = re.compile(r"[|\u2014\u2013]")


def src_hn_hiring():
    """Hacker News 'Ask HN: Who is hiring?' - newest monthly thread, comments
    carry a real ISO created_at so these are dated, not guessed."""
    out = []
    try:
        s = requests.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={"query": "\"Ask HN: Who is hiring?\"",
                    "tags": "story,author_whoishiring", "hitsPerPage": 6},
            headers=H, timeout=25).json()
        tid = None
        for h in s.get("hits", []):
            ti = (h.get("title") or "").lower()
            if "who is hiring" in ti:
                tid = h.get("objectID")
                break
        if not tid:
            return out
        item = requests.get(
            f"https://hn.algolia.com/api/v1/items/{tid}",
            headers=H, timeout=25).json()
    except Exception:
        return out

    for c in item.get("children", []) or []:
        raw = c.get("text") or ""
        if not raw:
            continue
        text = clean(re.sub(r"<[^>]+>", " ", html.unescape(raw)))
        if len(text) < 20:
            continue
        parts = [p.strip() for p in _HN_SPLIT.split(text) if p.strip()]
        if len(parts) < 2:
            continue
        company = parts[0][:60]
        role = ""
        for p in parts[1:]:
            if any(k in p.lower() for k in TECH_ROLE_WORDS):
                role = p
                break
        if not role:
            role = parts[1]
        loc = ""
        locw = ("remote", "onsite", "on-site", "hybrid", "india", "bengaluru",
                "bangalore", "hyderabad", "pune", "mumbai", "delhi", "gurgaon",
                "noida", "chennai", "kolkata", "usa", "europe", "worldwide",
                "anywhere", "canada", "germany", "london", "new york",
                "san francisco", "seattle", "austin", "berlin", "uk", "u.s.")
        for p in parts[1:]:
            if any(w in p.lower() for w in locw):
                loc = p
                break
        m = re.search(r"https?://[^\s\)\]\"'<>]+", text)
        url = m.group(0).rstrip(".,;") if m else ""
        if not url:
            url = f"https://news.ycombinator.com/item?id={c.get('id')}"
        out.append({
            "title": clean(role)[:100],
            "company": clean(company),
            "location": clean(loc),
            "url": url,
            "source": "HN Who is Hiring",
            "desc": text[:220],
            "posted": c.get("created_at") or "",
            "undated_ok": False,
        })
        if len(out) >= 40:
            break
    return out


YC_BOARDS = ["https://www.ycombinator.com/jobs/role/software-engineer",
             "https://www.ycombinator.com/jobs/role/all/india"]


def _yc_postings(txt):
    """Pull the balanced `"jobPostings": [...]` array out of the YC HTML."""
    i = txt.find('"jobPostings"')
    if i < 0:
        return []
    j = txt.find("[", i)
    if j < 0:
        return []
    depth, instr, esc = 0, False, False
    for k in range(j, len(txt)):
        ch = txt[k]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(txt[j:k + 1])
                except Exception:
                    return []
    return []


def src_yc_jobs():
    out, seen_u = [], set()
    for board in YC_BOARDS:
        try:
            txt = html.unescape(requests.get(board, headers=H, timeout=25).text)
        except Exception:
            continue
        for jp in _yc_postings(txt):
            title = clean(jp.get("title"))
            if not title:
                continue
            rel = jp.get("url") or ""
            url = rel if rel.startswith("http") else "https://www.ycombinator.com" + rel
            if not url or url in seen_u:
                continue
            seen_u.add(url)
            created = _rel_iso(jp.get("createdAt"))
            active = _rel_iso(jp.get("lastActive"))
            posted = created or ""
            if created:
                cdt, adt = _dt(created), (_dt(active) if active else None)
                now = datetime.now(timezone.utc)
                if cdt and (now - cdt).days > MAX_AGE_DAYS and adt \
                        and (now - adt).days <= MAX_AGE_DAYS:
                    posted = active      # old posting but sitting active on the board
            out.append({
                "title": title[:100],
                "company": clean(jp.get("companyName")),
                "location": clean(jp.get("location")),
                "url": url,
                "source": "YC Jobs",
                "desc": "",
                "posted": posted,
                "undated_ok": False,
            })
            if len(out) >= 40:
                return out
    return out


def src_wellfound():
    out = []
    try:
        txt = requests.get("https://wellfound.com/jobs", headers=H, timeout=25).text
    except Exception:
        return out
    for m in re.finditer(r'<a[^>]+href="(/jobs/\d+[^"]*)"[^>]*>(.*?)</a>', txt, re.S):
        href, inner = m.group(1), m.group(2)
        title = clean(re.sub(r"<[^>]+>", " ", inner))
        if not title or len(title) < 3:
            continue
        win = txt[m.end():m.end() + 900]
        comp = ""
        cm = re.search(r'<span[^>]*>([^<]{2,60})<!-- -->\s*[\u2022]', win)
        if cm:
            comp = clean(cm.group(1))
        plain = clean(re.sub(r"<[^>]+>", " \u2022 ", win))
        dm = re.search(r"(today|yesterday|\d+\s*(?:minute|hour|day|week|month)s?\s*ago|just posted)",
                       plain, re.I)
        posted = _rel_iso(dm.group(1)) if dm else ""
        cut = plain
        for tok in ("$", "\u20b9", "equity", "today", "yesterday", "ago"):
            p = cut.lower().find(tok.lower())
            if p > 0:
                cut = cut[:p]
        segs = [s.strip(" \u2022\u00b7,") for s in cut.split("\u2022")]
        segs = [s for s in segs if 2 < len(s) < 40]
        if comp and segs and comp.lower()[:12] in segs[0].lower():
            segs = segs[1:]
        loc = ", ".join(segs[:3])[:80]
        out.append({
            "title": title[:100],
            "company": comp,
            "location": loc,
            "url": "https://wellfound.com" + href,
            "source": "Wellfound",
            "desc": "",
            "posted": posted or "",
            "undated_ok": False,
        })
        if len(out) >= 30:
            break
    return out


GLASSDOOR_URLS = [
    "https://www.glassdoor.co.in/Job/india-software-engineer-jobs-SRCH_IL.0,5_IN115_KO6,23.htm",
    "https://www.glassdoor.co.in/Job/india-developer-jobs-SRCH_IL.0,5_IN115_KO6,15.htm",
]


def src_glassdoor():
    """Glassdoor India search. Cards carry no date and detail pages 403 for
    bots, so we trust the live search listing (live_verified)."""
    out, seen_u = [], set()
    for u in GLASSDOOR_URLS:
        try:
            txt = requests.get(u, headers=H, timeout=25).text
        except Exception:
            continue
        for m in re.finditer(r'href="(https://www\.glassdoor\.co\.in/job-listing/[^"]+)"', txt):
            link = html.unescape(m.group(1).split("?")[0])
            if link in seen_u:
                continue
            win = txt[max(0, m.start() - 3000):m.start()]
            tm = re.findall(r'JobCard_jobTitle__[^"]*"[^>]*>([^<]{2,90})', win)
            cm = re.findall(r'compactEmployerName__[^"]*"[^>]*>([^<]{2,60})', win)
            lm = re.findall(r'data-test="emp-location"[^>]*>([^<]{2,60})', win)
            title = clean(tm[-1]) if tm else ""
            if not title:
                continue
            seen_u.add(link)
            out.append({
                "title": title,
                "company": clean(cm[-1]) if cm else "",
                "location": clean(lm[-1]) if lm else "India",
                "url": link,
                "source": "Glassdoor",
                "desc": "",
                "posted": "",
                "undated_ok": False,
                "live_verified": True,
            })
            if len(out) >= 30:
                return out
    return out


def src_apna():
    """Apna.co (India). Cards have no date; the page is a live listing so we
    trust it (live_verified) - detail pages are 780KB and not worth fetching."""
    out, seen_u = [], set()
    for page in ("https://apna.co/jobs/software-developer-jobs",
                 "https://apna.co/jobs/software-engineer-jobs"):
        try:
            txt = requests.get(page, headers=H, timeout=25).text
        except Exception:
            continue
        for m in re.finditer(r'data-testid="job-card"', txt):
            win = txt[m.start():m.start() + 2500]
            hm = re.search(r'href="(/job/([a-z0-9-]+)/[^"]+)"', win)
            if not hm:
                continue
            href, city = hm.group(1), hm.group(2)
            if href in seen_u:
                continue
            tm = re.search(r"<h2[^>]*>([^<]{3,100})", win)
            title = clean(tm.group(1)) if tm else ""
            if not title:
                continue
            cm = re.search(r"<span[^>]*>([^<]{2,60})</span>", win)
            seen_u.add(href)
            out.append({
                "title": title[:100],
                "company": clean(cm.group(1)) if cm else "",
                "location": city.replace("-", " ").title() + ", India",
                "url": "https://apna.co" + href,
                "source": "Apna",
                "desc": "",
                "posted": "",
                "undated_ok": False,
                "live_verified": True,
            })
            if len(out) >= 30:
                return out
    return out


def src_dice():
    out, seen_u = [], set()
    try:
        txt = requests.get("https://www.dice.com/jobs?q=software+developer",
                           headers=H, timeout=25).text
    except Exception:
        return out
    card = re.compile(
        r'aria-label="View Details for ([^"(]+?)\s*\([^)]*\)"[^>]*?'
        r'href="(/job-detail/[^"]+)"')
    for m in card.finditer(txt):
        title, href = clean(m.group(1)), m.group(2)
        if not title or href in seen_u:
            continue
        win = txt[m.end():m.end() + 2500]
        cm = re.search(r'data-testid="job-card-company-name"[^>]*title="([^"]{2,80})"', win)
        lm = re.search(r'text-foreground-light">([^<]+)<!-- -->\s*[\u2022]\s*<!-- -->([^<]+)<', win)
        loc = clean(lm.group(1)) if lm else ""
        posted = _rel_iso(clean(lm.group(2))) if lm else None
        seen_u.add(href)
        out.append({
            "title": title[:100],
            "company": clean(cm.group(1)) if cm else "",
            "location": loc,
            "url": "https://www.dice.com" + href,
            "source": "Dice",
            "desc": "",
            "posted": posted or "",
            "undated_ok": False,
        })
        if len(out) >= 20:
            break
    return out


def src_builtin():
    out, seen_u = [], set()
    try:
        txt = requests.get("https://builtin.com/jobs/remote", headers=H, timeout=25).text
    except Exception:
        return out
    for m in re.finditer(r'<a[^>]+href="(/job/[a-z0-9\-]+/\d+)"[^>]*>(.*?)</a>', txt, re.S):
        href, inner = m.group(1), m.group(2)
        if href in seen_u:
            continue
        title = clean(re.sub(r"<[^>]+>", " ", inner))
        if not title or len(title) < 5:
            continue
        if title.lower() in ("apply now", "apply", "view job", "save", "see more jobs"):
            continue
        seen_u.add(href)
        out.append({
            "title": title[:100],
            "company": "",
            "location": "Remote",
            "url": "https://builtin.com" + href,
            "source": "BuiltIn",
            "desc": "",
            "posted": "",
            "undated_ok": False,
            "live_verified": True,
        })
        if len(out) >= 30:
            break
    return out


REDDIT_SUBS = ["developersIndia", "forhire", "RemoteJobs", "india"]


def src_reddit():
    """One subreddit per cycle (10 min apart) - Reddit 429s on rapid hits.
    Search feed beats /hot because we only want hiring/referral posts."""
    out = []
    sub = REDDIT_SUBS[int(time.time() // 600) % len(REDDIT_SUBS)]
    try:
        url = (f"https://www.reddit.com/r/{sub}/search.rss?q=hiring"
               "&restrict_sr=1&sort=new&t=month")
        r = requests.get(url, headers=H, timeout=25)
        if r.status_code != 200:
            return out
        xml = r.text
    except Exception:
        return out
    for entry in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        tm = re.search(r"<title[^>]*>(.*?)</title>", entry, re.S)
        title = clean(html.unescape(re.sub(r"<[^>]+>", " ", tm.group(1)))) if tm else ""
        if not title:
            continue
        low = title.lower()
        if "[for hire]" in low or "megathread" in low:
            continue
        if not any(k in low for k in ("[hiring]", "referral", "is hiring",
                                      "we're hiring", "we are hiring", "hiring for",
                                      "openings", "vacancy")):
            continue
        pm = re.search(r"<published>([^<]+)</published>", entry)
        lm = re.search(r'<link[^>]+href="([^"]+)"', entry)
        reddit_url = html.unescape(lm.group(1)) if lm else ""
        cm = re.search(r"<content[^>]*>(.*?)</content>", entry, re.S)
        raw = html.unescape(cm.group(1)) if cm else ""
        body = clean(re.sub(r"<[^>]+>", " ", raw))
        em = re.search(r'href="(https?://(?!www\.reddit\.com|reddit\.com|redd\.it)[^"]+)"', raw)
        url = html.unescape(em.group(1)) if em else reddit_url
        company = ""
        cmat = re.search(r"[\u2014\u2013-]\s*([A-Z][\w&.,' ]{2,40})", title)
        if cmat:
            company = clean(cmat.group(1))
        out.append({
            "title": title[:100],
            "company": company,
            "location": "India" if sub == "developersIndia" else "",
            "url": url,
            "source": "Reddit",
            "desc": body[:200],
            "posted": pm.group(1) if pm else "",
            "undated_ok": False,
        })
        if len(out) >= 20:
            break
    return out


GH_BOARDS = ["groww", "slice", "udemy", "twilio", "vercel", "airbnb", "figma",
             "stripe", "affirm", "robinhood", "databricks", "airtable"]


def src_greenhouse():
    out, seen_u = [], set()
    for b in GH_BOARDS:
        try:
            js = requests.get(
                f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs",
                headers=H, timeout=25).json()
        except Exception:
            continue
        jobs = js.get("jobs", [])
        jobs.sort(key=lambda j: (j.get("first_published") or ""), reverse=True)
        for j in jobs[:12]:
            url = j.get("absolute_url") or ""
            if not url or url in seen_u:
                continue
            seen_u.add(url)
            out.append({
                "title": clean(j.get("title"))[:100],
                "company": clean(j.get("company_name")) or b.title(),
                "location": clean((j.get("location") or {}).get("name")),
                "url": url,
                "source": "Greenhouse",
                "desc": "",
                "posted": j.get("first_published") or "",
                "undated_ok": False,
            })
    return out


LEVER_BOARDS = ["cred", "meesho"]


def src_lever():
    out, seen_u = [], set()
    for b in LEVER_BOARDS:
        try:
            js = requests.get(
                f"https://api.lever.co/v0/postings/{b}?mode=json",
                headers=H, timeout=25).json()
        except Exception:
            continue
        for j in (js or [])[:15]:
            url = j.get("hostedUrl") or ""
            if not url or url in seen_u:
                continue
            seen_u.add(url)
            cat = j.get("categories") or {}
            created, posted = j.get("createdAt"), ""
            if isinstance(created, (int, float)):
                posted = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat()
            out.append({
                "title": clean(j.get("text"))[:100],
                "company": b.title(),
                "location": clean(cat.get("location")),
                "url": url,
                "source": "Lever",
                "desc": "",
                "posted": posted,
                "undated_ok": False,
            })
    return out


ASHBY_BOARDS = ["ramp", "cursor", "linear", "vanta", "supabase", "posthog", "modal"]


def src_ashby():
    out, seen_u = [], set()
    for b in ASHBY_BOARDS:
        try:
            js = requests.get(
                f"https://api.ashbyhq.com/posting-api/job-board/{b}",
                headers=H, timeout=25).json()
        except Exception:
            continue
        jobs = js.get("jobs", [])
        jobs.sort(key=lambda j: (j.get("publishedAt") or ""), reverse=True)
        for j in jobs[:12]:
            url = j.get("jobUrl") or ""
            if not url or url in seen_u:
                continue
            seen_u.add(url)
            out.append({
                "title": clean(j.get("title"))[:100],
                "company": b.title(),
                "location": clean(j.get("location")),
                "url": url,
                "source": "Ashby",
                "desc": "",
                "posted": j.get("publishedAt") or "",
                "undated_ok": False,
            })
    return out


# Telegram feed is strictly Internshala-only (same policy as agents.py).
SOURCES = [
    ("Internshala", src_internshala),
    ("Internshala (fresh)", src_internshala_fresh),
]
# kept as an alias so older scripts/imports keep working
_ALL_SOURCES = SOURCES


# ---------- telegram ----------

def tg_config():
    return C.telegram_config()


def tg_send(text, keyboard=None):
    token, chat_id = tg_config()
    if not token or not chat_id:
        log("telegram not configured")
        return False
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = keyboard
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json=payload, timeout=15,
        )
        if r.status_code != 200:
            log(f"tg HTTP {r.status_code}: {r.text[:120]}")
            return False
        return True
    except Exception as e:
        log(f"tg ERR {type(e).__name__}")
        return False


def tailor_resume(job):
    """Generate a per-company tailored resume.

    Uses the user's own build_resume.py HTML template (unchanged).
    Only objective / skill_order / lead_projects shift per company.
    Returns (bytes, filename) or None.
    """
    if pdf_tailor is None:
        return None
    try:
        pdf, note = pdf_tailor.build_pdf(
            job.get("title", ""), job.get("company", ""), job.get("desc", "")
        )
        if not pdf:
            log(f"  tailor failed: {note}")
            return None
        return pdf.read_bytes(), f"{pdf_tailor.slug(job.get('company','company'))}_Resume.pdf"
    except Exception as e:
        log(f"  tailor failed: {type(e).__name__} {str(e)[:70]}")
        return None


def tg_send_document(data, filename, caption=""):
    token, chat_id = tg_config()
    if not token or not chat_id:
        return False
    try:
        import io
        files = {"document": (filename, io.BytesIO(data))}
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendDocument",
            data={"chat_id": chat_id, "caption": caption[:1000]},
            files=files, timeout=60,
        )
        if r.status_code != 200:
            log(f"tg doc HTTP {r.status_code}: {r.text[:120]}")
            return False
        return True
    except Exception as e:
        log(f"tg doc ERR {type(e).__name__}")
        return False


STARTUP_WORDS = ("startup", "start-up", "early stage", "seed", "series a", "series b",
                 "series c", "y combinator", "bootstrapped", "newly founded", "founder",
                 "unicorn", "vc funded", "well funded", "fast growing")


def is_free_long(job):
    blob = " ".join(str(job.get(k,'')) for k in ('title','company','desc','source')).lower()
    long = any(k in blob for k in ['6 month','6 months','1 year','1-year','2 year','2 years','3 year','3 years','lifetime','permanent','full time','full-time'])
    free = any(k in blob for k in ['free','no fee','no fees','zero fee','0 fee','free of cost','no cost','zero cost'])
    has_paid = any(p in blob for p in PAID_HINTS)
    if free and (long or not has_paid): return True
    if long and not has_paid: return True
    return False


INDIA_CITIES = ["india", "hyderabad", "bengaluru", "bangalore", "delhi", "gurgaon",
                "gurugram", "noida", "mumbai", "chennai", "pune", "kolkata",
                "jaipur", "ahmedabad", "coimbatore", "indore", "surat", "thane",
                "visakhapatnam", "vijayawada", "patna", "lucknow", "kanpur",
                "nagpur", "bhopal", "chandigarh", "mohali", "dehradun", "mysuru",
                "amritsar", "jalandhar", "ludhiana", "patiala", "pathankot",
                "gurdaspur", "hoshiarpur", "kapurthala", "bathinda", "punjab",
                "jammu", "noida", "ghaziabad", "faridabad", "ropar", "jamnagar"]
FOREIGN_MARKERS = ["paris", "zurich", "zrich", "berlin", "munich", "london", "new york",
                   "san francisco", "seattle", "austin", "boston", "toronto", "vancouver",
                   "amsterdam", "dublin", "singapore", "tokyo", "sydney",
                   "melbourne", "doha", "dubai", "riyadh", "abu dhabi", "jakarta",
                   "manila", "kuala lumpur", "seoul", "taipei", "helsinki", "stockholm",
                   "copenhagen", "oslo", "warsaw", "krakow", "prague", "lisbon", "madrid",
                   "barcelona", "milan", "rome", "hamburg", "frankfurt", "stuttgart",
                   "denver", "chicago", "los angeles", "atlanta", "miami", "dallas",
                   "houston", "phoenix", "los angeles", "on-site)"]
INSTITUTE_HINTS = ("foundation", "institute", "college", "university", "academy",
                  "school", "trust", "ng\u00d6", "ngo", "charity", "pathshala",
                  "education", "training center", "training centre", "sewa",
                  "learning solutions", "edutech", "skilling", "polytechnic",
                  "iit ", "nit ", "iim ", "bootcamp", "vocational")

BIG_COMPANIES = ("amazon", "google", "microsoft", "meta", "apple", "netflix",
                 "infosys", "tcs", "wipro", "hcl", "tech mahindra", "accenture",
                 "cognizant", "capgemini", "deloitte", "ey ", "kpmg", "pwc",
                 "ibm", "oracle", "sap ", "adobe", "salesforce", "uber", "ola",
                 "swiggy", "zomato", "flipkart", "paytm", "razorpay", "zoho",
                 "cred", "phonepe", "myntra", "jiomart", "reliance", "tata",
                 "ltimindtree", "mindtree", "mphasis", "hexaware", "wells fargo",
                 "jpmorgan", "goldman", "visa ", "mastercard", "goldmansachs",
                 "siemens", "bosch", "philips", "samsung", "intel", "nvidia",
                 "cisco", "vmware", "dell ", "hp ", "lenovo", "airtel", "vodafone",
                 "justdial", "naukri", "indeed", "linkedin", "twitter", "openai",
                 "anthropic", "deepmind", "bytedance", "alibaba", "tencent",
                 "salesforce", "snowflake", "databricks", "stripe", "shopify",
                 "airbnb", "figma", "vercel", "twilio", "udemy", "groww", "slice",
                 "meesho", "affirm", "robinhood", "ramp", "supabase", "linear",
                 "posthog", "vanta", "cursor", "modal")

def is_institute_company(job):
    """Drop college/NGO/training-style employers - user wants real companies."""
    c = str(job.get('company') or '').lower()
    t = str(job.get('title') or '').lower()
    blob = c + ' | ' + t
    if any(h in blob for h in INSTITUTE_HINTS):
        return True
    if any(w in t for w in ('campus', 'placement drive', 'fresher training')):
        return True
    return False

def is_big_company(job):
    c = str(job.get('company') or '').lower()
    if not c or c.strip() in ('?', '-'):
        return False
    return any(b in c for b in BIG_COMPANIES)

INDIA_SOURCES = ("Internshala", "Unstop", "Cutshort", "Apna", "Shine")

def is_india_focused(job):
    # IoT-ONLY mode: allow IoT jobs from ALL platforms (India + remote/global)
    # so the user gets maximum IoT supply. Non-IoT jobs keep the strict India gate.
    title = str(job.get('title') or '').lower()
    is_iot = any(k in title for k in ("iot", "internet of things", "smart home",
                                     "home automation", "mqtt", "esp32"))
    loc = str(job.get('location') or '').lower()
    src = str(job.get('source') or '')
    if is_iot:
        # IoT: allow India, remote, online, WFH, and global board postings
        if src in INDIA_SOURCES:
            return True
        if any(c in loc for c in INDIA_CITIES):
            return True
        if 'remote' in loc or 'online' in loc or 'wfh' in loc or 'work from home' in loc:
            return True
        if any(f in loc for f in FOREIGN_MARKERS):
            # allow if source is a global tech board (IoT roles there)
            if src in ("Dice", "Greenhouse", "Lever", "Ashby", "BuiltIn", "Wellfound",
                       "Amazon (careers API)", "YC Jobs", "HN Who is Hiring",
                       "Shine", "LinkedIn (guest)"):
                return True
            return False
        return True
    # non-IoT: strict India gate (unchanged)
    if src in INDIA_SOURCES:
        return True
    if any(c in loc for c in INDIA_CITIES):
        return True
    if any(f in loc for f in FOREIGN_MARKERS):
        return False
    if 'remote' in loc or 'online' in loc:
        return False
    return False


def is_startup(job):
    src=str(job.get("source")or"").lower(); comp=str(job.get("company")or"").lower(); title=str(job.get("title")or"").lower(); txt=f"{src} {comp} {title}"
    for k in ["startup","founder","yc","y combinator","incubator","seed","early stage"]:
        if k in txt: return True
    return False


def fmt(job):
    lines = []
    if is_startup(job):
        lines.append("🚀 <b>STARTUP HIRING</b>")
    lines.append(f"<b>{job['title']}</b>")
    if job.get("company"):
        lines.append(f"🏢 {job['company']}")
    if job.get("location"):
        lines.append(f"📍 {job['location']}")
    extra = []
    if job.get("stipend"):
        extra.append(f"💰 {job['stipend']}")
    if job.get("experience"):
        extra.append(f"💼 {job['experience']}")
    if extra:
        lines.append(" | ".join(extra))
    if job.get("posted"):
        lines.append(f"🗓 Posted: {job['posted']}")
    lines.append(f"🔗 {job['source']}")
    if job.get("desc"):
        lines.append(f"\n{job['desc'][:400]}")
    if job.get("url"):
        lines.append(f"\n<a href=\"{job['url']}\">Apply / Details →</a>")
    return "\n".join(lines)


# ---------- main ----------

# tokens that must match as whole words (avoid 'ai' in 'Paid', 'intern' in
# 'Internal', 'ml' in 'html', 'sde' in nothing-but-still)
_STRICT_TECH = {"ai", "ml", "sde", "sdet", "sql", "sre", "qa",
                "r&d", "c++", "iot", "fresher", "graduate", "nlp", "osint"}
_INTERN_RE = re.compile(r"\bintern(?:ship|s|ships|ing)?\b")


def _tech_hit(t):
    for k in TECH_ROLE_WORDS:
        if k == "intern":
            if _INTERN_RE.search(t):
                return k
        elif k in _STRICT_TECH or not k.isalpha():
            pat = r"(?<![a-z0-9])" + re.escape(k) + r"(?:s)?(?![a-z0-9])"
            if re.search(pat, t):
                return k
        elif re.search(r"(?<![a-z0-9])" + re.escape(k), t):
            return k            # stem/prefix match, e.g. engineer -> engineering
    return None


def is_tech_role(title):
    t = (title or "").lower()
    if any(b in t for b in BLOCK_WORDS):
        return False
    return _tech_hit(t) is not None


# ---- role scope -----------------------------------------------------------
# Built from Abhishek's own profile: B.Tech CSE - Python, Embedded C, C++,
# Arduino/Raspberry Pi, IoT, Flask/web, AI/ML, security. His listed target
# roles are Python Developer, IoT Developer, Software Engineer, AI/ML Intern,
# Security Researcher - so the feed covers his whole field (embedded + software
# + AI/security), not robotics alone.
HARDWARE_WORDS = (
    "iot", "internet of things", "internet-of-things",
    "embedded", "embedded systems", "firmware",
    "microcontroller", "micro-controller", "micro controller", "mcu",
    "robotics", "robotic", "robot", "autonomous", "ros",
    "mechatronics", "mechatronic",
    "placement", "campus", "campus drive", "off-campus", "on-campus",
    "fresher", "graduate trainee", "young graduate", "trainee",
    "esp32", "arduino", "raspberry", "mqtt", "sensor",
)

# wider scope: hardware-adjacent + the software / AI / security roles a CSE
# fresher applies to
SCOPE_WORDS = HARDWARE_WORDS + (
    "electronics", "electronic", "electrical", "automation", "automated",
    "vlsi", "pcb", "drone", "drones", "sensor", "sensors", "instrumentation",
    "plc", "scada", "semiconductor", "arduino", "raspberry",
    "placement", "campus", "campus drive", "off-campus", "on-campus",
    "graduate trainee", "young graduate", "fresher", "entry level",
    "esp32", "stm32", "rtos", "freertos", "ble", "bluetooth",
    "mqtt", "modbus", "uart", "spi", "i2c", "embedded linux",
)

# other engineering branches / functions that are NOT his field
SCOPE_BLOCK = (
    "mechanical", "civil", "chemical", "aerospace", "aeronautical",
    "automobile", "metallurg", "textile", "agricultur", "biotech", "pharma",
    "architecture", "architect", "interior", "structural", "thermal",
    "hydraulic", "geotech", "mining", "petroleum", "receptionist", "bpo",
)

# slug pre-gate for the sitemap scan: deliberately narrow so a 10-minute
# refresh opens a few hundred detail pages, never the whole ~1200/day site
SITEMAP_PREGATE = (
    "iot", "internet-of-things", "smart-home", "home-automation",
    "mqtt", "esp32", "iot-developer", "embedded", "firmware",
    "robotics", "robot", "placement", "campus",
)


def is_hardware_role(title):
    """IoT + Embedded + Robotics ONLY. Placement/campus drives included.
    Python/software/AI/security/data-entry/trainer/senior roles are OUT.
    """
    t = (title or "").lower()
    if not t:
        return False
    import re as _re
    # use word boundaries for short keys to avoid "spi" in "hospitality"
    _short = {"iot", "mcu", "ros", "spi", "uart", "i2c", "mqtt"}
    _long = ("internet of things", "internet-of-things", "embedded", "firmware",
             "microcontroller", "robotics", "robot", "robotic", "autonomous",
             "mechatronics", "mechatronic", "drone", "esp32", "arduino",
             "raspberry", "modbus")
    ok = any(k in t for k in _long)
    if not ok:
        for k in _short:
            if _re.search(r"(?<![a-z0-9])" + _re.escape(k) + r"(?![a-z0-9])", t):
                ok = True
                break
    if not ok:
        return False
    hard_block = ("marketing", "content", "social media", "influencer", "seo",
                  "video editing", "graphic design", "customer support", "bpo",
                  "voice process", "data entry", "teacher", "tutor", "counselor",
                  "chef", "cook", "delivery", "driver", "warehouse", "store",
                  "editor", "event", "finance", "accountant", "hr ", "recruiter",
                  "mechanical", "civil", "chemical", "technical support",
                  "medical", "therapist", "clinical", "sales", "business development",
                  "trainer", "instructor", "teaching", "faculty", "educator", "senior",
                  "lead", "manager", "director", "principal", "staff",
                  "internal audit", "placement operations", "placement coordinator")
    return not any(b in t for b in hard_block)




SENIOR_MARKERS = ("senior", "sr.", "sr ", "lead", "principal", "staff",
                   "architect", "manager", "director", "head of", "vp ", "vice president",
                   "5+ years", "5+ yrs", "6+ years", "7+ years", "8+ years",
                   "10+ years", "experienced", "expert",)

JUNIOR_MARKERS = ("intern", "fresher", "graduate", "entry level", "entry-level",
                  "junior", "associate", "trainee", "apprentice", "0-1", "0-2",
                  "1-2", "1-3", "1 year", "1-year", "1+ year", "6 month", "6-month")

def is_early_career(title):
    """True if the role is internship/fresher/junior/1-yr friendly."""
    t = " " + (title or "").lower() + " "
    # drop explicitly non-fresher experience asks (2+ years) first
    m = re.search(r"(\d+)\s*(?:\+|to|-|\u2013)?\s*(\d+)?\s*year", t)
    if m and int(m.group(1)) >= 2:
        return False
    # junior/fresher markers win: an internship title stays junior even if it
    # contains words like 'lead' (e.g. 'Lead Research - Internship')
    if any(j in t for j in JUNIOR_MARKERS):
        return True
    # senior markers only apply when no junior marker is present
    if any(s in t for s in SENIOR_MARKERS):
        return False
    return True


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    state = load_json(STATE, {"seen": [], "count": 0})
    seen = set(state.get("seen", []))

    today = datetime.now().strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["sent_today"] = 0
    sent_today = state.get("sent_today", 0)
    remaining = DAILY_CAP - sent_today
    log("=" * 50)
    if remaining <= 0:
        log(f"daily cap reached ({DAILY_CAP}). stopping until tomorrow.")
        return
    log(f"daily cap {DAILY_CAP} | sent today {sent_today} | remaining {remaining}")

    log(f"fetching {len(SOURCES)} sources (no login needed)")
    all_jobs = []
    for name, fn in SOURCES:
        try:
            got = fn()
            log(f"  {name}: {len(got)} matched")
            all_jobs.extend(got)
        except Exception as e:
            log(f"  {name}: ERR {type(e).__name__} {str(e)[:60]}")

    # dedupe within run
    uniq, batch = {}, []
    for j in all_jobs:
        key = (j["title"].lower()[:45], j.get("company", "").lower()[:25])
        if key in uniq:
            continue
        uniq[key] = 1
        batch.append(j)

    # quality gate: tech roles only
    tech = [j for j in batch if is_tech_role(j.get("title", ""))]
    log(f"matched {len(batch)} | tech-only {len(tech)} | blocked {len(batch) - len(tech)}")

    # freshness gate: drop anything stale, past deadline, or explicitly closed
    dated = [j for j in tech if j.get("posted") or j.get("deadline")]
    undated = [j for j in tech if not (j.get("posted") or j.get("deadline"))]

    kept, stale_reasons = [], {}
    for j in dated:
        ok, why = is_fresh(j)
        if ok:
            kept.append(j)
        else:
            stale_reasons[why] = stale_reasons.get(why, 0) + 1
    if undated:
        log(f"undated listings held for live check: {len(undated)}")
    top_dated = kept[:limit * 2]

    fresh = [j for j in top_dated if j.get("url") and j["url"] not in seen]
    # condense the stale tally: count by category, not one entry per age
    stale_summary = ", ".join(
        f"{k.split()[0]}d x{v}" if k.endswith("d old") else f"{k} x{v}"
        for k, v in sorted(stale_reasons.items(), key=lambda x: -x[1])[:5])
    log(f"fresh tech jobs: {len(fresh)} | dropped {sum(stale_reasons.values())} stale"
        + (f" ({stale_summary})" if stale_summary else ""))

    # fill any shortfall with undated listings, but only after verifying the
    # apply page is genuinely open (these carry no date to trust)
    if len(fresh) < limit and undated:
        need = limit - len(fresh)
        cands = [j for j in undated if j.get("url") and j["url"] not in seen][:need * 3]
        log(f"verifying {len(cands)} undated listings live...")
        for j in cands:
            if len(fresh) >= limit:
                break
            ok, why = verify_live(j)
            if ok:
                fresh.append(j)
            else:
                stale_reasons[f"undated-{why}"] = stale_reasons.get(f"undated-{why}", 0) + 1

    sent = 0
    docs = 0
    for j in fresh[:limit]:
        if sent_today + sent >= DAILY_CAP:
            log("daily cap hit during loop")
            break
        kb = None
        if j.get("url"):
            kb = {"inline_keyboard": [
                [{"text": "⚡ Apply", "url": j["url"]}],
            ]}
        if tg_send(fmt(j), keyboard=kb):
            sent += 1
            seen.add(j["url"])
            log(f"  sent: {j['title'][:60]}")
            # per-company tailored resume (same template, content shifted)
            if DO_RESUME and j.get("source") != "LinkedIn":
                out = tailor_resume(j)
                if out:
                    data, fname = out
                    cap = (f"📄 {j.get('company','Company')} — tailored for "
                           f"'{j['title']}'\nTemplate fixed, content matched to this role.")
                    if tg_send_document(data, fname, cap):
                        docs += 1
                        log(f"  resume: {fname}")
                    time.sleep(2)
            time.sleep(2)

    # merge instead of blind overwrite: src_unstop() advances unstop_page while
    # this function runs, and a stale save would reset it back to the old page
    fresh = load_json(STATE, {})
    fresh["seen"] = list(seen)[-4000:]
    fresh["count"] = state.get("count", 0) + sent
    fresh["resumes"] = state.get("resumes", 0) + docs
    fresh["sent_today"] = sent_today + sent
    fresh["last_run"] = datetime.now().isoformat()
    save_json(STATE, fresh)
    log(f"done. sent {sent} | {docs} resumes | today {fresh['sent_today']}/{DAILY_CAP} "
        f"| lifetime {fresh['count']} | unstop_page {fresh.get('unstop_page', 1)}")


# name -> fetcher, used by the multi-agent orchestrator (agents.py)
SOURCE_MAP = dict(SOURCES)


if __name__ == "__main__":
    main()
