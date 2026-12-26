"""Per-company resume tailoring.

Single fixed TEMPLATE (layout never changes). Only content shifts:
  - headline / summary line reflects the target role
  - skill ordering puts the role's keywords first (ATS)
  - projects are reordered so the most relevant ones lead
  - identical structure every time so the template stays stable
"""
import json, re, sys
from pathlib import Path

import config as C

PROFILE = C.PROFILE_FILE
OUTDIR = C.DATA_DIR / "tailored_resumes"

TECH_KEYWORDS = [
    "python", "java", "c++", "c", "javascript", "typescript", "react", "node",
    "sql", "mongodb", "aws", "docker", "kubernetes", "tensorflow", "pytorch",
    "flask", "django", "fastapi", "git", "linux", "embedded", "iot", "robotics",
    "arduino", "raspberry pi", "firmware", "microcontroller", "machine learning",
    "deep learning", "nlp", "computer vision", "automation", "api", "rest",
    "mqtt", "opencv", "prompt engineering", "ai agent", "reverse engineering",
    "cybersecurity", "game security", "html", "css", "flask",
]

ROLE_FAMILY = {
    "python":     {"headline": "Python Developer | Automation | AI Agents"},
    "data":       {"headline": "Python Developer | Data Engineering | Automation"},
    "embedded":   {"headline": "Embedded Systems & IoT Developer"},
    "iot":        {"headline": "IoT & Embedded Systems Developer"},
    "hardware":   {"headline": "Embedded Systems & Hardware Developer"},
    "electronics":{"headline": "Embedded Systems & Electronics Developer"},
    "ai":         {"headline": "AI/ML & Agentic Automation Developer"},
    "ml":         {"headline": "AI/ML & Agentic Automation Developer"},
    "security":   {"headline": "Security Researcher | Reverse Engineering"},
    "devops":     {"headline": "Automation & DevOps Developer"},
    "frontend":   {"headline": "Full Stack Developer | Python & JavaScript"},
    "full stack": {"headline": "Full Stack Developer | Python & JavaScript"},
    "marketing":  {"headline": "Software Developer | Automation & Web"},
    "sales":      {"headline": "Software Developer | Automation & Web"},
    "business":   {"headline": "Software Developer | Automation & Web"},
}


def load_profile():
    return json.loads(PROFILE.read_text(encoding="utf-8-sig"))


def keywords(text):
    low = (text or "").lower()
    return [k for k in TECH_KEYWORDS if k in low]


def pick_headline(title, jd_keywords):
    blob = ((title or "") + " " + " ".join(jd_keywords)).lower()
    best, best_score = None, 0
    for fam, info in ROLE_FAMILY.items():
        score = sum(1 for k in jd_keywords if k in fam) + (3 if fam in blob else 0)
        if score > best_score:
            best, best_score = info["headline"], score
    return best or "Software Developer | Python | IoT | Automation"


def order_skills(skills, jd_keywords):
    ordered = []
    for kw in jd_keywords:
        for s in skills:
            if kw in s.lower() and s not in ordered:
                ordered.append(s)
    for s in skills:
        if s not in ordered:
            ordered.append(s)
    return ordered


def order_projects(projects, jd_keywords):
    def score(p):
        blob = (p.get("name", "") + " " + p.get("description", "") + " "
                + " ".join(p.get("tech", []))).lower()
        return sum(1 for k in jd_keywords if k in blob)
    return sorted(projects, key=score, reverse=True)


def build(profile, job_title, company, jd_text=""):
    jd_keywords = keywords((job_title or "") + " " + (jd_text or ""))
    headline = pick_headline(job_title, jd_keywords)
    skills = order_skills(profile.get("skills", []), jd_keywords)
    projects = order_projects(profile.get("projects", []), jd_keywords)
    edu = profile.get("education", [{}])[0]

    # ---- fixed template ----
    L = []
    L.append(profile["name"].upper())
    L.append(headline)
    L.append(f"{profile['preferences']['location']}  |  {profile['email']}  |  {profile['phone']}")
    L.append(profile.get("linkedin", ""))
    L.append("=" * 70)
    L.append("")
    L.append("SUMMARY")
    role = job_title or "Software Engineer"
    co = f" at {company}" if company else ""
    summary = profile.get("summary") or profile.get("about") or (
        f"Hands-on experience in {', '.join(jd_keywords[:3]) if jd_keywords else 'software development'}. "
        f"Targeting {role}{co}."
    )
    L.append(summary)
    L.append("")
    L.append("TECHNICAL SKILLS")
    L.append(" | ".join(skills))
    L.append("")
    L.append("EDUCATION")
    L.append(f"{edu.get('degree','')} - {edu.get('institution','')} ({edu.get('status','')})")
    L.append("")
    L.append("PROJECTS")
    for p in projects:
        L.append(f"* {p['name']}  [{', '.join(p.get('tech', []))}]")
        L.append(f"  {p['description']}")
    L.append("")
    L.append("TARGET ROLES")
    L.append(", ".join(profile.get("target_roles", [])))
    return "\n".join(L)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", (s or "unknown").lower()).strip("_")[:38]


def main():
    profile = load_profile()
    OUTDIR.mkdir(exist_ok=True)
    jobs = []
    if len(sys.argv) > 1 and Path(sys.argv[1]).exists():
        jobs = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    else:
        jobs = [{"title": "Python Developer Intern", "company": "Acme Corp", "desc": ""}]
    for j in jobs:
        txt = build(profile, j.get("title", ""), j.get("company", ""), j.get("desc", ""))
        f = OUTDIR / f"{slug(j.get('company',''))}__{slug(j.get('title',''))}.txt"
        f.write_text(txt, encoding="utf-8")
        print("wrote", f.name)


if __name__ == "__main__":
    main()