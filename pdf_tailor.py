"""Optional bridge: generate a per-company tailored PDF resume using an external
`build_resume.py` HTML template (set RESUME_TEMPLATE_PROJECT in .env).

Template NEVER changes - only objective, skill_order and lead_projects shift,
which build_resume.render() already supports.
"""
import json, re, subprocess, sys
from pathlib import Path

import config as C

PROJ = C.env_path("RESUME_TEMPLATE_PROJECT")
SRC = PROJ / "src" if PROJ else None
BUILD = SRC / "build_resume.py" if SRC else None
RESUME_DATA = SRC / "resume_data.json" if SRC else None
OUT = (PROJ / "out" / "apply") if PROJ else (C.DATA_DIR / "tailored_pdfs")

# which resume projects map to which role family
PROJECT_MAP = {
    "python": ["Multi-Agent Automation System", "AI Laptop Control Assistant"],
    "ai":     ["Multi-Agent Automation System", "AI Laptop Control Assistant"],
    "data":   ["Multi-Agent Automation System", "AI Laptop Control Assistant"],
    "embedded": ["Driver Safety System", "Smart Home Automation"],
    "iot":    ["Smart Home Automation", "Air Quality Monitoring"],
    "hardware": ["Driver Safety System", "Air Quality Monitoring"],
    "electronics": ["Driver Safety System", "Smart Home Automation"],
    "security": ["Reverse Engineering & Game Security"],
    "frontend": ["Multi-Agent Automation System"],
    "devops": ["Multi-Agent Automation System"],
    "web":    ["AI Laptop Control Assistant"],
}

SKILL_ORDER_BY_FAMILY = {
    "python": ["Languages", "Automation & AI", "Embedded & IoT", "Tools", "Security"],
    "embedded": ["Embedded & IoT", "Languages", "Tools", "Automation & AI", "Security"],
    "iot": ["Embedded & IoT", "Tools", "Languages", "Automation & AI", "Security"],
    "ai": ["Automation & AI", "Languages", "Tools", "Embedded & IoT", "Security"],
    "security": ["Security", "Tools", "Languages", "Automation & AI", "Embedded & IoT"],
    "web": ["Languages", "Tools", "Automation & AI", "Embedded & IoT", "Security"],
}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "unknown").lower()).strip("-")


def family_of(text):
    t = (text or "").lower()
    for fam in ("embedded", "hardware", "electronics", "security", "iot",
                "ai", "data", "devops", "frontend", "web", "python"):
        if fam in t:
            return fam
    return "python"


def objective_for(role, company):
    fam = family_of(role)
    focus = {
        "python": "Python engineering, automation and backend services",
        "data": "Python, data handling and automation pipelines",
        "embedded": "embedded C/C++, firmware and microcontroller systems",
        "iot": "IoT devices, sensors and connected systems",
        "hardware": "hardware-software integration and prototyping",
        "electronics": "electronics and embedded system design",
        "ai": "AI agents, automation and applied machine learning",
        "security": "security research, reverse engineering and analysis",
        "frontend": "web interfaces backed by Python services",
        "web": "web development with Python and JavaScript",
        "devops": "automation, tooling and deployment workflows",
    }[fam]
    return (f"Targeting {role}"
            + (f" at {company}" if company else "")
            + f". Hands-on project depth in {focus}, with shipped prototypes "
              f"covering firmware, backend services and automation.")


def build_pdf(role, company, desc="", jd=""):
    """Returns (pdf_path, note). Uses the user's own template unchanged."""
    if BUILD is None or not BUILD.exists() or RESUME_DATA is None or not RESUME_DATA.exists():
        return None, "RESUME_TEMPLATE_PROJECT not configured or build_resume.py missing"
    resume = json.loads(RESUME_DATA.read_text(encoding="utf-8"))
    fam = family_of(role + " " + (jd or ""))

    d = json.loads(json.dumps(resume))
    d["objective"] = objective_for(role, company)
    d["skill_order"] = SKILL_ORDER_BY_FAMILY.get(fam, SKILL_ORDER_BY_FAMILY["python"])
    leads = PROJECT_MAP.get(fam, PROJECT_MAP["python"])
    names = {p.get("name", "").lower(): p.get("name") for p in d.get("projects", [])}
    d["lead_projects"] = [names[n.lower()] for n in leads if n.lower() in names][:2]

    wid = slug(company) + "__" + slug(role)
    workdir = OUT / "jobfeed" / wid
    workdir.mkdir(parents=True, exist_ok=True)
    datafile = workdir / "data.json"
    datafile.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")

    pdf = workdir / f"{slug(company)}_Resume.pdf"
    r = subprocess.run([sys.executable, str(BUILD), "--data", str(datafile),
                        "--out", str(pdf)], capture_output=True, text=True, timeout=180)
    if pdf.exists() and pdf.stat().st_size > 1000:
        return pdf, f"ok {pdf.stat().st_size}B family={fam}"
    return None, f"failed: {(r.stderr or r.stdout).strip()[:160]}"


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else "Python Developer Intern"
    comp = sys.argv[2] if len(sys.argv) > 2 else "Test Corp"
    p, note = build_pdf(role, comp)
    print(note)
    print(p)