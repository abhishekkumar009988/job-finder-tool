"""
Daily HR-email discovery + verified application sending.

Flow (one run per day):
  1. Collect company names from Internshala/fresher job caches and known HR pool.
  2. Open Internshala/company pages and search web for real HR/careers emails.
  3. Keep only role-based addresses (hr@, careers@, recruitment@, ...).
  4. Verify each candidate with SMTP RCPT against the configured Gmail account.
     Only confirmed addresses are promoted into _verified_emails.json.
  5. Run auto_mailer with the daily cap and dedupe rules.

Nothing is fabricated: if search/verification fails, the address stays in the
unverified candidate pool and is never counted as a successful application.

Usage:
  python daily_mail_run.py                 # discover + dry-run (no sending)
  python daily_mail_run.py --live          # discover + actually send
  python daily_mail_run.py --no-discover --dry
"""
import os
import sys
import json
import smtplib
import ssl
import time
import re
from pathlib import Path
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import config as C
import auto_mailer
from websearch import websearch

BASE = Path(__file__).parent
DATA = C.DATA_DIR
HR_FILE = DATA / "_hr_contacts.json"
VERIFIED_FILE = DATA / "_verified_emails.json"
JOBS_FILE = DATA / "_all_jobs.json"
CANDIDATE_FILE = DATA / "_hr_candidates.json"
DAILY_LOG = DATA / "_daily_mail_run.log"
JOBFEED_DATA = DATA

COMPANY_LIMIT = 40
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Only HR / recruiting / talent / founder-style role mailboxes; no guessed addresses.
SAFE_PREFIXES = (
    "hr", "careers", "career", "recruitment", "recruit", "recruiting",
    "hiring", "jobs", "resume", "talent", "apply", "people", "campus",
    "placement", "ta", "founder", "ceo",
)
IGNORE_EMAIL_DOMAINS = {
    "internshala.com", "example.com", "sentry.io", "wixpress.com",
    "cloudflare.com", "googleapis.com", "gstatic.com", "sentry-next.wixpress.com",
}
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}


def note(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with DAILY_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return default


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _company_name(v):
    return str(v or "").strip()


def known_companies():
    companies = {}
    def add(name, score=1):
        name = _company_name(name)
        if not name or len(name) < 3:
            return
        key = name.lower()
        companies[key] = max(companies.get(key, 0), score)

    # Internshala/fresher caches first (user asked for these sources).
    is_cache = _read_json(JOBFEED_DATA / "internshala_cache.json", {})
    items = is_cache.get("items", []) if isinstance(is_cache, dict) else []
    for job in items:
        if isinstance(job, dict):
            add(job.get("company"), 100)

    for path in (DATA / "_jobs_lastweek.json", DATA / "_internshala_fresh_embedded.json", DATA / "_internshala_fresher_core_today.json"):
        data = _read_json(path, [])
        if isinstance(data, list):
            for job in data:
                if isinstance(job, dict):
                    add(job.get("company") or job.get("company_name"), 80)

    for job in _read_json(JOBS_FILE, []):
        if isinstance(job, dict):
            add(job.get("company"), 40)

    for c in _read_json(VERIFIED_FILE, []):
        if isinstance(c, dict):
            add(c.get("company"), 20)

    ranked = sorted(companies.items(), key=lambda kv: (-kv[1], kv[0]))
    # preserve original-ish casing by lookup
    casing = {}
    for src in (items, _read_json(JOBS_FILE, []), _read_json(VERIFIED_FILE, [])):
        if isinstance(src, list):
            for row in src:
                if isinstance(row, dict):
                    n = _company_name(row.get("company") or row.get("company_name"))
                    if n:
                        casing.setdefault(n.lower(), n)
    return [casing.get(k, k.title()) for k, _ in ranked]


def existing_emails():
    emails = set()
    for path in (VERIFIED_FILE, HR_FILE, CANDIDATE_FILE):
        for c in _read_json(path, []):
            if isinstance(c, dict):
                e = c.get("hr_email") or c.get("email") or ""
                if e:
                    emails.add(str(e).lower())
    return emails


def _is_role_email(email):
    email = str(email or "").lower().strip(".,;:")
    if not re.match(r"^[\w.+-]+@[\w-]+\.[\w.-]+$", email):
        return False
    local, _, domain = email.partition("@")
    if not domain or domain in IGNORE_EMAIL_DOMAINS:
        return False
    if domain.endswith(".png") or domain.endswith(".jpg"):
        return False
    return any(local.startswith(p) for p in SAFE_PREFIXES)


def _fetch(url, timeout=12):
    try:
        r = requests.get(url, headers=H, timeout=timeout, allow_redirects=True)
        if r.status_code == 200 and "text/html" in r.headers.get("content-type", ""):
            return r.text
    except Exception:
        return ""
    return ""


def _extract_emails_from_html(html_text):
    found = set()
    for email in EMAIL_RE.findall(html_text or ""):
        email = email.lower().strip(".,;:")
        if _is_role_email(email):
            found.add(email)
    return found


def _company_site_from_internshala(detail_html):
    soup = BeautifulSoup(detail_html or "", "html.parser")
    bad_hosts = (
        "internshala.com", "google.com", "facebook.com", "instagram.com",
        "linkedin.com", "youtube.com", "twitter.com", "x.com", "whatsapp.com",
        "wa.me", "apple.com", "play.google.com", "t.me", "telegram.me",
    )
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.startswith("http"):
            continue
        host = urlparse(href).netloc.lower()
        if not host or any(x in host for x in bad_hosts):
            continue
        # prefer likely company domains over media/share links
        if "utm_" in href.lower() and "internshala" in href.lower():
            continue
        return href
    return ""


def _candidate(email, company, source, url=""):
    return {
        "company": company,
        "hr_email": email.lower(),
        "source": source,
        "verified": False,
        "found": datetime.now().isoformat(timespec="seconds"),
        "url": url,
    }


def discover_from_internshala(limit=COMPANY_LIMIT):
    """Extract real HR/careers emails from Internshala-listed company websites."""
    cache = _read_json(JOBFEED_DATA / "internshala_cache.json", {})
    items = cache.get("items", []) if isinstance(cache, dict) else []
    have = existing_emails()
    found = []
    seen_companies = set()

    for job in items:
        if len(found) >= limit:
            break
        if not isinstance(job, dict):
            continue
        company = _company_name(job.get("company"))
        if not company or company.lower() in seen_companies:
            continue
        detail_url = job.get("url")
        if not detail_url:
            continue
        seen_companies.add(company.lower())
        detail_html = _fetch(detail_url)
        if not detail_html:
            continue
        # direct emails on detail page (rare, but real)
        for email in _extract_emails_from_html(detail_html):
            if email in have:
                continue
            have.add(email)
            found.append(_candidate(email, company, "internshala_company_page", detail_url))
            note(f"discovered {company}: {email} (internshala page)")
            break
        if any(c["company"].lower() == company.lower() for c in found):
            continue

        site = _company_site_from_internshala(detail_html)
        if not site:
            continue
        base = "{0.scheme}://{0.netloc}".format(urlparse(site))
        for path in [site, urljoin(base, "/careers"), urljoin(base, "/career"), urljoin(base, "/jobs"), urljoin(base, "/contact"), urljoin(base, "/about"), urljoin(base, "/contact-us")]:
            page = _fetch(path)
            if not page:
                continue
            emails = _extract_emails_from_html(page)
            for email in emails:
                if email in have:
                    continue
                have.add(email)
                found.append(_candidate(email, company, "internshala_company_website", path))
                note(f"discovered {company}: {email} ({path})")
                break
            if any(c["company"].lower() == company.lower() for c in found):
                break
        time.sleep(0.5)

    return found


def discover(limit=COMPANY_LIMIT):
    """Find role-based HR emails via Internshala company pages + web search."""
    have = existing_emails()
    found = []

    # 1) Real company websites linked from Internshala listings.
    found.extend(discover_from_internshala(limit=limit))

    # 2) Web search for bulk-hiring/campus/fresher companies.
    companies = [c for c in known_companies() if c]
    seen_companies = {c["company"].lower() for c in found}
    for company in companies:
        if len(found) >= limit:
            break
        if company.lower() in seen_companies:
            continue
        seen_companies.add(company.lower())
        queries = [
            f'"{company}" HR email careers India fresher hiring',
            f'"{company}" campus recruitment contact email India',
            f'"{company}" careers contact HR email',
        ]
        hits = []
        for query in queries:
            for result in websearch(query, num=3):
                text = f"{result.get('title','')} {result.get('snippet','')} {result.get('link','')}"
                for email in EMAIL_RE.findall(text):
                    email = email.lower().strip(".,;:")
                    if not _is_role_email(email) or email in have:
                        continue
                    have.add(email)
                    hits.append(_candidate(email, company, "daily_discovery_web", result.get("link", "")))
            if hits:
                break
        if hits:
            found.append(hits[0])
            note(f"discovered {company}: {hits[0]['hr_email']} (web)")
        time.sleep(0.5)

    # 3) Bulk-hiring/campus-drive generic searches (freshers, India).
    bulk_queries = [
        "India IT company bulk hiring freshers HR careers email contact",
        "campus placement drive 2026 software fresher hiring HR email India",
        "mass hiring fresher software engineer company HR contact email India",
    ]
    for query in bulk_queries:
        if len(found) >= limit:
            break
        for result in websearch(query, num=5):
            text = f"{result.get('title','')} {result.get('snippet','')} {result.get('link','')}"
            for email in EMAIL_RE.findall(text):
                email = email.lower().strip(".,;:")
                if not _is_role_email(email) or email in have:
                    continue
                have.add(email)
                company = urlparse(result.get("link", "")).netloc.replace("www.", "") or "Company"
                found.append(_candidate(email, company, "daily_discovery_bulk_web", result.get("link", "")))
                note(f"discovered bulk: {email} ({company})")
                if len(found) >= limit:
                    break

    if found:
        candidates = _read_json(CANDIDATE_FILE, [])
        # dedupe candidates
        seen = {str(c.get('hr_email','')).lower() for c in candidates if isinstance(c, dict)}
        for c in found:
            e = c.get('hr_email','').lower()
            if e and e not in seen:
                candidates.append(c)
                seen.add(e)
        _write_json(CANDIDATE_FILE, candidates)
    note(f"discovery done: {len(found)} new candidates")
    return found


def eligible_from_database():
    """Daily 'find mails' step: pick real, verified, not-yet-contacted HR addresses
    from the local contact database. No address is invented here."""
    contacts = auto_mailer.load_hr_contacts()
    used_emails = auto_mailer.sent_keys()
    used_companies = auto_mailer.sent_companies()
    eligible = []
    for contact in contacts:
        email = contact["email"]
        company = contact["company"]
        key = f"{company}:{email}".lower()
        if key in used_emails or company.lower() in used_companies:
            continue
        if not auto_mailer._safe_local_part(email):
            continue
        eligible.append(contact)
    note(f"database discovery: {len(eligible)} unsent verified HR mails found")
    return eligible


def verify_candidate(email, config):
    """SMTP RCPT probe. True only when the server explicitly accepts (250)."""
    sender = config.get("sender_email", "")
    password = config.get("app_password", "")
    host = config.get("smtp_server", "smtp.gmail.com")
    port = int(config.get("smtp_port", 465))
    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, context=context, timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.starttls(context=context)
        with server:
            server.ehlo()
            server.login(sender, password)
            server.docmd(f"MAIL FROM:<{sender}>")
            code, _ = server.docmd(f"RCPT TO:<{email}>")
            return code == 250
    except Exception as exc:
        note(f"verify failed for {email}: {type(exc).__name__}")
        return False


def promote_verified():
    """Verify candidates once, then move accepted ones to the send pool."""
    config = auto_mailer.load_config()
    if not config.get("configured"):
        note("email config missing; skipping verification")
        return 0

    candidates = _read_json(CANDIDATE_FILE, [])
    if not candidates:
        return 0

    verified = _read_json(VERIFIED_FILE, [])
    verified_before = len(verified)
    verified_emails = {str(c.get("hr_email", "")).lower() for c in verified}
    remaining = []

    for candidate in candidates:
        email = str(candidate.get("hr_email", "")).lower()
        if not email or email in verified_emails:
            continue
        if verify_candidate(email, config):
            verified.append({
                "company": candidate.get("company", ""),
                "hr_email": email,
                "hr_name": "",
                "source": "daily_discovery_verified",
                "verified_at": datetime.now().isoformat(timespec="seconds"),
            })
            verified_emails.add(email)
            note(f"verified {candidate.get('company')}: {email}")
        else:
            remaining.append(candidate)
        time.sleep(1)

    _write_json(VERIFIED_FILE, verified)
    _write_json(CANDIDATE_FILE, remaining)
    promoted = len(verified) - verified_before
    note(f"promoted {promoted} verified contacts; {len(remaining)} remain candidates")
    return promoted


def main():
    args = sys.argv[1:]
    live = "--live" in args
    do_discover = "--no-discover" not in args
    do_verify = "--no-verify" not in args
    dry = not live

    if do_discover:
        discover()
        if do_verify:
            promote_verified()
        else:
            note("--no-verify: candidates saved but not promoted to send pool")

    eligible_from_database()

    result = auto_mailer.send_bulk(
        role="Software Engineer / Python / AI-ML (Fresher)",
        max_emails=auto_mailer.DAILY_MAIL_CAP,
        dry_run=dry,
        include_pool=False,
    )
    note(json.dumps({k: v for k, v in result.items() if k != "results"}, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
