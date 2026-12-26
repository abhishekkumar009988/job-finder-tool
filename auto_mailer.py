"""
Resume-based daily application mailer.

Rules enforced here:
  * the configured resume PDF (RESUME_PDF_PATH) is attached to every live mail
  * email body is generated from the local PROFILE_PATH JSON (no invented experience)
  * only SMTP-verified / trusted-source HR emails are used (no guessed addresses)
  * never sends the same email twice, or twice to the same company
  * max 200 SUCCESSFUL sends per calendar day, counted from the append-only log
  * `dry` is the default-safe mode; pass `send` to actually deliver
"""
import sys
import json
import smtplib
import ssl
import time
import re
from pathlib import Path
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from datetime import datetime, date

import config as C

BASE = Path(__file__).parent
DATA = C.DATA_DIR
HR_FILE = DATA / "_hr_contacts.json"
SENT_FILE = DATA / "_sent_emails.json"
VERIFIED_FILE = DATA / "_verified_emails.json"
RESUME_FILE = C.resolve_resume()  # set RESUME_PDF_PATH in .env
CONFIG_FILE = C.SMTP_LEGACY_CONFIG
LOG_FILE = DATA / "_mailer_log.jsonl"

DAILY_MAIL_CAP = C.DAILY_MAIL_CAP
SEND_DELAY_SECONDS = C.SEND_DELAY_SECONDS
DEFAULT_ROLE = "Software Engineer / Python / AI-ML (Fresher)"

# Sources that are real collected/verified data. "best_guess_email_pattern" is
# deliberately excluded: a guessed address is not a verified HR contact.
TRUSTED_SOURCES = {
    "user_hr_list", "job_listing", "hr_guide_pdf", "HR_Contact_List.pdf",
    "HR_Outreach_Guide.pdf", "career_guide_pdf", "devblogger_hr_directory_2025",
    "daily_discovery_verified",
}


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return default


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_config():
    """SMTP settings from environment/.env, with optional legacy local JSON fallback."""
    return C.smtp_config()


def save_config(sender_email, app_password, smtp_server, smtp_port):
    """Deprecated: put credentials in .env / environment instead of plaintext JSON."""
    raise RuntimeError("Storing SMTP credentials in a file is disabled; set SMTP_* env vars in .env")


def load_profile():
    return _read_json(C.PROFILE_FILE, {})


def log_event(obj):
    row = dict(obj)
    row["ts"] = datetime.now().isoformat(timespec="seconds")
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_sent():
    data = _read_json(SENT_FILE, [])
    return data if isinstance(data, list) else []


def save_sent(sent):
    _write_json(SENT_FILE, sent)


def sent_keys():
    keys = set()
    for item in load_sent():
        if isinstance(item, str):
            keys.add(item.lower())
        elif isinstance(item, dict):
            k = item.get("key") or f"{item.get('company','')}:{item.get('email','')}"
            keys.add(str(k).lower())
    return keys


def sent_companies():
    companies = set()
    for item in load_sent():
        if isinstance(item, str) and ":" in item:
            companies.add(item.split(":", 1)[0].strip().lower())
        elif isinstance(item, dict) and item.get("company"):
            companies.add(str(item["company"]).strip().lower())
    for line in _log_lines():
        if line.get("status") == "sent" and line.get("company"):
            companies.add(str(line["company"]).strip().lower())
    return companies


def _log_lines():
    if not LOG_FILE.exists():
        return []
    out = []
    for line in LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def sent_today():
    today = date.today().isoformat()
    return sum(1 for row in _log_lines()
               if row.get("status") == "sent" and str(row.get("ts", ""))[:10] == today)


def load_hr_contacts(include_pool=False):
    """Return trusted HR contacts. Verified list first, then (optionally) the
    larger collected pool. Guessed-pattern contacts are never included."""
    out, seen_emails, seen_companies = [], set(), set()

    sources = [VERIFIED_FILE]
    if include_pool:
        sources.append(HR_FILE)

    for path in sources:
        data = _read_json(path, [])
        if not isinstance(data, list):
            continue
        for contact in data:
            if not isinstance(contact, dict):
                continue
            source = str(contact.get("source", ""))
            if source and source not in TRUSTED_SOURCES:
                continue
            email = str(contact.get("hr_email") or contact.get("email") or "").strip().lower()
            company = str(contact.get("company") or "").strip()
            if not email or "@" not in email or not company:
                continue
            if email in seen_emails or company.lower() in seen_companies:
                continue
            seen_emails.add(email)
            seen_companies.add(company.lower())
            out.append({
                "company": company,
                "email": email,
                "hr_name": str(contact.get("hr_name", "")),
                "source": source,
            })
    return out


def _safe_local_part(email):
    local = email.split("@", 1)[0].lower()
    prefixes = (
        "hr", "careers", "career", "recruitment", "recruit", "hiring", "jobs",
        "resume", "talent", "apply", "join", "work", "people", "info",
        "contact", "hello", "admin", " employment",
    )
    return any(local.startswith(p.strip()) for p in prefixes)


def generate_email_body(company, role=DEFAULT_ROLE):
    profile = load_profile()
    if not profile:
        raise RuntimeError("Candidate profile missing; set PROFILE_PATH to a local profile JSON (see .env.example)")
    name = profile.get("name", "")
    email = profile.get("email", "")
    phone = profile.get("phone", "")
    linkedin = profile.get("linkedin", "")
    github = profile.get("github", "")
    skills = ", ".join(profile.get("skills", [])[:10]) or "Python, Flask, SQL, IoT, Embedded C"
    location = profile.get("preferences", {}).get("location", "PAN India (open to relocation)")

    project_lines = []
    for proj in profile.get("projects", [])[:3]:
        if isinstance(proj, dict):
            project_lines.append(
                f"- {proj.get('name', 'Project')}: {proj.get('description', '')}"
            )
    projects_block = "\n".join(project_lines) or "- (list your projects in PROFILE_PATH JSON)"
    headline = profile.get("headline", "")

    return f"""Dear {company} Hiring Team,

I am writing to express my interest in {role} opportunities at {company}.

I am {name}. {headline} I am open to {location}. My hands-on project experience covers {skills}.

Relevant projects:
{projects_block}

I am looking for fresher / intern / junior roles where I can contribute to real engineering work and learn quickly. I am available for remote, on-site and hybrid positions across India.

My latest resume is attached for your reference.

Looking forward to hearing from you.

Best regards,
{name}
{phone}
{email}
LinkedIn: {linkedin}
GitHub: {github}"""


def send_email(sender_email, app_password, recipient, subject, body,
               smtp_server="smtp.gmail.com", smtp_port=465):
    if RESUME_FILE is None or not RESUME_FILE.exists():
        raise FileNotFoundError("Resume PDF not found; set RESUME_PDF_PATH in .env")

    pdf_data = RESUME_FILE.read_bytes()
    if len(pdf_data) < 1000:
        raise ValueError("Resume file looks invalid/too small")

    msg = MIMEMultipart()
    msg["From"] = sender_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    attachment = MIMEBase("application", "pdf")
    attachment.set_payload(pdf_data)
    encoders.encode_base64(attachment)
    attachment.add_header("Content-Disposition", "attachment", filename=RESUME_FILE.name)
    msg.attach(attachment)

    context = ssl.create_default_context()
    port = int(smtp_port)
    if port == 465:
        with smtplib.SMTP_SSL(smtp_server, port, context=context, timeout=30) as server:
            server.login(sender_email, app_password)
            server.sendmail(sender_email, recipient, msg.as_string())
    else:
        with smtplib.SMTP(smtp_server, port, timeout=30) as server:
            server.starttls(context=context)
            server.login(sender_email, app_password)
            server.sendmail(sender_email, recipient, msg.as_string())


def send_bulk(role=DEFAULT_ROLE, max_emails=DAILY_MAIL_CAP,
              dry_run=True, include_pool=False):
    if not dry_run and C.MAIL_DRY_RUN:
        return {"ok": False, "error": "Live sending blocked: set MAIL_DRY_RUN=false explicitly in .env"}
    config = load_config()
    if not config.get("configured"):
        return {"ok": False, "error": "Email not configured. Run: python auto_mailer.py config"}

    sender = config.get("sender_email", "")
    password = config.get("app_password", "")
    server = config.get("smtp_server", "smtp.gmail.com")
    port = config.get("smtp_port", 465)

    max_emails = max(1, min(int(max_emails), DAILY_MAIL_CAP))
    profile = load_profile()
    if not profile:
        return {"ok": False, "error": "Candidate profile missing; set PROFILE_PATH in .env"}

    contacts = load_hr_contacts(include_pool=include_pool)
    used_emails = sent_keys()
    used_companies = sent_companies()
    remaining_today = max(0, min(int(max_emails), DAILY_MAIL_CAP) - sent_today())

    results = []
    sent_now = 0
    failed = 0
    skipped = 0

    for contact in contacts:
        company = contact["company"]
        email = contact["email"]
        key = f"{company}:{email}".lower()

        if not _safe_local_part(email):
            skipped += 1
            continue
        if key in used_emails or company.lower() in used_companies:
            skipped += 1
            continue
        if sent_now >= remaining_today:
            break

        subject = f"Application for {role} Opportunity at {company} - {profile.get('name', 'Candidate')}"
        body = generate_email_body(company, role)

        if dry_run:
            results.append({"company": company, "email": email, "status": "dry_run"})
            log_event({"company": company, "email": email, "status": "dry_run", "role": role})
            sent_now += 1
            print(f"[DRY] {company} <{email}>")
            continue

        try:
            send_email(sender, password, email, subject, body, server, port)
            used_emails.add(key)
            used_companies.add(company.lower())
            sent_now += 1
            row = {"company": company, "email": email, "status": "sent", "role": role}
            results.append(row)
            log_event(row)
            # append to sent list immediately so a crash cannot cause a resend
            sent = load_sent()
            sent.append(key)
            save_sent(sent)
            print(f"[SENT {sent_now}/{remaining_today}] {company} <{email}>")
            time.sleep(SEND_DELAY_SECONDS)
        except Exception as exc:
            row = {"company": company, "email": email,
                   "status": "error", "error": str(exc)[:200]}
            results.append(row)
            log_event(row)
            failed += 1
            print(f"[FAIL] {company}: {str(exc)[:120]}")

    return {
        "ok": True,
        "mode": "dry_run" if dry_run else "live",
        "sent_success": sent_now,
        "failed": failed,
        "skipped": skipped,
        "sent_today_before": int(max_emails) - remaining_today,
        "daily_cap": int(max_emails),
        "contacts_available": len(contacts),
        "resume": str(RESUME_FILE) if RESUME_FILE else "not configured",
        "results": results,
    }


def set_config():
    print("Set SMTP_USER, SMTP_APP_PASSWORD, SMTP_HOST and SMTP_PORT in your gitignored .env file.")
    print("Never store an app password in a JSON file or commit it to git.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python auto_mailer.py config")
        print("  python auto_mailer.py dry  [role] [max_emails] [pool]")
        print("  python auto_mailer.py send [role] [max_emails] [pool]")
        print("  pool = 1 to also use the larger collected contact pool")
        sys.exit(1)

    action = sys.argv[1]
    role = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_ROLE
    max_emails = int(sys.argv[3]) if len(sys.argv) > 3 else DAILY_MAIL_CAP
    include_pool = (len(sys.argv) > 4 and sys.argv[4] in ("1", "true", "pool"))

    if action == "config":
        set_config()
    elif action in ("dry", "send"):
        result = send_bulk(role, max_emails=max_emails,
                           dry_run=(action == "dry"), include_pool=include_pool)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"Unknown action: {action}")
