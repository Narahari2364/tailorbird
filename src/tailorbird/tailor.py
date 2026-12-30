"""Tailor the resume to one job.

    python -m tailorbird.tailor brief <job_id>
        Picks the projects and bullets that fit the job and writes a brief plus a rewrite file to fill in:
        data/tailor/<job_id>/brief.md and data/tailor/<job_id>/rewrite.json

    python -m tailorbird.tailor --top 10
        Fully automatic for the 10 best open jobs (your first-priority term first): Claude Code rewrites the
        bullets headlessly (tailorbird.rewriter, `claude -p`, no API key), the honesty check runs, and the
        resume is built. Jobs whose rewrites still fail after 3 tries are flagged, not built.

    python -m tailorbird.tailor auto <job_id>
        The same for one job.

    python -m tailorbird.tailor build <job_id> [--rewrite data/tailor/<job_id>/rewrite.json]
        Checks every rewritten bullet against profile/facts.md (tailorbird.honesty) and refuses to build if
        any fails. Then builds the .docx with src/tailorbird/resume_layout.js, converts it to PDF (Word,
        LibreOffice fallback), fills the page, checks one page / no bottom gap, and writes a before/after
        review file next to the PDF. The job moves to status 'tailored'. Tailorbird never applies anywhere.

Content comes only from profile/facts.md and profile/skills.json: nothing is invented. Keywords you can
defend may appear in bullets and skills lines, "learning" keywords only on a Learning line, and any other
keyword is a true gap that never goes on the resume (it is added to reports/learn_queue.md instead).
"""

from __future__ import annotations

import argparse
import difflib
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from tailorbird import facts as facts_mod
from tailorbird import guide as guide_mod
from tailorbird import honesty, pdf, rewriter
from tailorbird.config import DATA_DIR, PROJECT_ROOT, REPORTS_DIR, SKILLS_PATH, setup_logging
from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.pipeline import ranked
from tailorbird import targets

log = logging.getLogger(__name__)

RESUMES_DIR = PROJECT_ROOT / "resumes"
TAILOR_DIR = DATA_DIR / "tailor"
USAGE_PAUSE_FILE = DATA_DIR / "tailor_usage_pause.json"   # written when the Claude usage limit stops a run
EXIT_USAGE_LIMIT = 3
LAYOUT_JS = PROJECT_ROOT / "src" / "tailorbird" / "resume_layout.js"

N_PROJECTS = 4
BULLETS_PER_PROJECT = 2           # exactly two bullets per project
EXPERIENCE_BULLETS = 3
FILL_TARGET_PT = 6.0              # aim to leave this much space above the bottom margin
LINE_PT = 12.2                    # one line of 10 pt Calibri
LARGE_GAP_PT = 3 * LINE_PT        # above this, add real content instead of stretching the spacing

# A fixed line shown on every resume. Override it in profile/skills.json: "concepts_line": {"label": ..., "items": [...]}
# (an empty "items" list leaves the line out).
DEVELOPMENT_CONCEPTS = ["Object-Oriented Design", "Design Patterns", "Data Structures", "Algorithms",
                        "RESTful Architecture", "Debugging"]
CONCEPTS_LABEL = "Development Concepts"

# Skills lines. Only can_defend skills are placed; anything not listed here lands in "Testing & Tools".
# Override in profile/skills.json: "skill_groups": [["Languages", ["Python", ...]], ...]
SKILL_GROUPS = [
    ("Languages", ["Python", "JavaScript", "TypeScript", "SQL", "Java", "C++", "C", "R", "Kotlin", "HTML", "CSS",
                   "Bash"]),
    ("Full-Stack & Web", ["React", "Next.js", "React Native", "Node.js", "Express", "FastAPI", "Flask", "REST APIs", "JWT",
                          "PWA", "Firebase", "Android"]),
    ("Data Engineering", ["PostgreSQL", "MongoDB", "MySQL", "SQLAlchemy", "Apache Airflow", "PySpark", "ETL", "ELT",
                          "Data Modeling", "Data Warehousing", "Data Quality", "BeautifulSoup"]),
    ("AI/ML", ["Machine Learning", "TensorFlow", "Keras", "PyTorch", "scikit-learn", "Neural Networks",
               "Anomaly Detection", "Agentic AI", "LLM API Integration", "GitHub Copilot", "Statistics"]),
    ("Data Analysis & Visualization", ["Pandas", "NumPy", "Data Visualization", "Streamlit", "Plotly",
                                       "Microsoft Excel", "Microsoft Office"]),
    ("Cloud & DevOps", ["AWS", "Vercel", "Docker", "GitHub Actions", "CI/CD", "Git", "Linux", "Monitoring"]),
    ("Testing & Tools", ["pytest", "unittest", "Automated Testing", "cProfile", "Agile", "SDLC"]),
]
MAX_SKILLS_PER_LINE = 10


def _apply_skill_overrides(path: Path = SKILLS_PATH) -> None:
    """Use the skill groups and fixed concepts line from profile/skills.json when it defines them."""
    global SKILL_GROUPS, DEVELOPMENT_CONCEPTS, CONCEPTS_LABEL
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    if data.get("skill_groups"):
        SKILL_GROUPS = [(label, list(names)) for label, names in data["skill_groups"]]
    line = data.get("concepts_line")
    if isinstance(line, dict):
        CONCEPTS_LABEL = line.get("label", CONCEPTS_LABEL)
        DEVELOPMENT_CONCEPTS = list(line.get("items", DEVELOPMENT_CONCEPTS))


_apply_skill_overrides()


GUIDE: guide_mod.Guide | None = None     # loaded from profile/resume_guide.md on first use


def current_guide() -> guide_mod.Guide:
    global GUIDE
    if GUIDE is None:
        GUIDE = guide_mod.load()
    return GUIDE


class TailorError(RuntimeError):
    pass


class TailorFlagged(TailorError):
    """Rewrites still failed the honesty check after the last try: no resume, job needs a look."""


# --------------------------------------------------------------------------- planning

@dataclass
class Pick:
    """A chosen facts.md section and which of its bullets go on the resume."""
    entry: facts_mod.Entry
    bullet_idx: list[int]
    score: int = 0


@dataclass
class Plan:
    job: sqlite3.Row
    job_keywords: list[str]
    experience: list[Pick]
    projects: list[Pick]
    skills: list[tuple[str, list[str]]]
    learning: list[str]
    gaps: list[str]
    notes: list[str] = field(default_factory=list)


def _kw(matcher: KeywordMatcher, text: str) -> set[str]:
    return set(matcher.extract(text))


def _pick_bullets(entry: facts_mod.Entry, n: int, job_kw: set[str], matcher: KeywordMatcher) -> list[int]:
    usable = [i for i, b in enumerate(entry.bullets) if b in entry.usable_bullets]
    ranked = sorted(usable, key=lambda i: (-len(_kw(matcher, entry.bullets[i]) & job_kw), i))
    return sorted(ranked[:n])            # keep facts.md order on the page


def make_plan(job: sqlite3.Row, facts: facts_mod.Facts, matcher: KeywordMatcher,
              experience_bullets: int = EXPERIENCE_BULLETS, n_projects: int = N_PROJECTS) -> Plan:
    job_kw_list = matcher.extract(f"{job['title']}\n{job['description'] or ''}")
    job_kw = set(job_kw_list)

    experience = [Pick(e, _pick_bullets(e, experience_bullets, job_kw, matcher)) for e in facts.experience]

    bonus, roles = guide_bonus(job, facts, current_guide())
    candidates = []
    for order, p in enumerate(facts.projects):
        if len(p.usable_bullets) < BULLETS_PER_PROJECT:
            continue                     # rule 7 needs two real bullets
        score = len(_kw(matcher, p.text) & job_kw & matcher.can_defend) + bonus.get(p.key, 0)
        if p.key in PREFER:
            score += PREFER_BONUS        # you asked for this project on every resume in this run
        candidates.append((score, order, p))
    candidates.sort(key=lambda t: (-t[0], t[1]))
    lead_rt, n_lead = lead_role(job, current_guide())
    if lead_rt and not PREFER:
        # The main role type's first-listed project(s) lead (two for data roles); the rest follow by score.
        lead = [c for name in lead_rt.projects[:n_lead] for c in candidates if _matches_project(name, c[2])]
        candidates = lead + [c for c in candidates if c not in lead]
    projects = [Pick(p, _pick_bullets(p, BULLETS_PER_PROJECT, job_kw, matcher), score)
                for score, _, p in candidates[:n_projects]]

    skills = build_skills(job_kw_list, matcher)
    learning = [k for k in job_kw_list if k in matcher.learning]
    gaps = [k for k in job_kw_list if k not in matcher.can_defend and k not in matcher.learning]
    plan = Plan(job, job_kw_list, experience, projects, skills, learning, gaps)
    if roles:
        plan.notes.append("Guide role types: " + ", ".join(roles))
    if lead_rt and not PREFER:
        plan.notes.append(f"Main role ({lead_rt.label}): leads with " + ", ".join(lead_rt.projects[:n_lead]))
    return plan


_DATA_ROLE = re.compile(r"^data (engineering|science)|analytic", re.I)
_LEAD_ROLE = re.compile(r"full[\s-]?stack|software|^AI/ML|applied ai", re.I)


def lead_role(job: sqlite3.Row, guide: guide_mod.Guide):
    """(role type, how many of its listed projects lead the resume), or (None, 0).

    Data roles lead with their first two projects; software, full-stack and AI/ML roles with their first one."""
    rt = data_role(job, guide)
    if rt:
        return rt, 2
    roles = guide.matching_roles(job["title"], job["description"] or "")
    if roles and _LEAD_ROLE.search(roles[0][0].label):
        return roles[0][0], 1
    return None, 0


def data_role(job: sqlite3.Row, guide: guide_mod.Guide):
    """The guide's data role type (data engineering, data science / analytics) if it is this job's main role.

    It is the main role when it is the strongest match, or when the job title itself names it
    (e.g. "Software Engineering Co-op (Data Platform)", "Data Analyst Intern")."""
    roles = guide.matching_roles(job["title"], job["description"] or "")
    data = [rt for rt, _ in roles if _DATA_ROLE.search(rt.label)]
    if not data:
        return None
    if _DATA_ROLE.search(roles[0][0].label):
        return roles[0][0]
    for rt in data:
        if rt.pattern and rt.pattern.search(job["title"] or ""):
            return rt
    return None


def _matches_project(name: str, entry: facts_mod.Entry) -> bool:
    """Guide names are often short ("Stock ETL", "E-Commerce"): every word must appear in the project name."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    have = set(re.findall(r"[a-z0-9]+", entry.name.lower()))
    return bool(words) and all(w in have for w in words)


PREFER: set[str] = set()            # project keys to always include (--prefer); empty = guide and keywords decide
PREFER_BONUS = 100
GUIDE_POSITION_BONUS = [6, 5, 4, 3, 2]       # first-listed project for a matching role type scores highest


def guide_bonus(job: sqlite3.Row, facts: facts_mod.Facts, guide: guide_mod.Guide) -> tuple[dict, list[str]]:
    """Extra score per project from the guide's "Which projects to pick" section.

    The strongest matching role type gives full bonus by list position; the next one gives half."""
    bonus: dict[str, float] = {}
    roles = guide.matching_roles(job["title"], job["description"] or "")[:2]
    for rank, (rt, _) in enumerate(roles):
        weight = 1.0 if rank == 0 else 0.5
        for pos, name in enumerate(rt.projects):
            for p in facts.projects:
                if _matches_project(name, p):
                    add = weight * GUIDE_POSITION_BONUS[min(pos, len(GUIDE_POSITION_BONUS) - 1)]
                    bonus[p.key] = max(bonus.get(p.key, 0), add) if rank == 0 else bonus.get(p.key, 0) + add
    for line in guide.avoid:                 # "Do not use the X ..." lines
        for p in facts.projects:
            if p.name.lower() in line.lower():
                bonus[p.key] = bonus.get(p.key, 0) - 100
    return bonus, [rt.label for rt, _ in roles]


def build_skills(job_kw: list[str], matcher: KeywordMatcher) -> list[tuple[str, list[str]]]:
    """Group can_defend skills into lines; skills the job asks for come first in each line."""
    concepts = {matcher._canonical(c) for c in DEVELOPMENT_CONCEPTS}
    placed: dict[str, str] = {}
    for label, names in SKILL_GROUPS:
        for n in names:
            c = matcher._canonical(n)
            if c in matcher.can_defend and c not in placed:
                placed[c] = label
    for c in sorted(matcher.can_defend - concepts - set(placed)):
        log.warning("Skill %r has no group in SKILL_GROUPS; listing it under Testing & Tools", c)
        placed[c] = "Testing & Tools"

    wanted = [k for k in job_kw if k in matcher.can_defend]
    lines = []
    for label, names in SKILL_GROUPS:
        members = [c for c, g in placed.items() if g == label and c not in concepts]
        hit = [k for k in wanted if k in members]
        rest = [c for c in members if c not in hit]
        chosen = hit + rest[:max(0, MAX_SKILLS_PER_LINE - len(hit))]
        if chosen:
            lines.append((label, chosen, len(hit)))
    lines.sort(key=lambda t: (t[0] != "Languages", -t[2]))     # Languages first, then most relevant
    return [(label, chosen) for label, chosen, _ in lines]


COMPACT_FILLER = 4   # compact mode: skills the job did not ask for, kept per line


def compact_skills(plan: "Plan", filler: int = COMPACT_FILLER) -> None:
    """Last resort for a page that is one or two lines too long: keep every skill the job asks for and only
    `filler` others per line. Skills the job does not name never count toward the match, so nothing is lost."""
    wanted = set(plan.job_keywords)
    out = []
    for label, items in plan.skills:
        hit = [i for i in items if i in wanted]
        out.append((label, hit + [i for i in items if i not in wanted][:filler]))
    plan.skills = out


# --------------------------------------------------------------------------- rewrites

def bullet_key(entry: facts_mod.Entry, idx: int) -> str:
    return f"{entry.key}#{idx}"


def apply_rewrites(plan: Plan, facts: facts_mod.Facts, matcher: KeywordMatcher, rewrite: dict | None):
    """Return ({key: final text}, summary, problems). problems is a list of strings; empty means all passed."""
    rewrite = rewrite or {}
    given = dict(rewrite.get("bullets") or {})
    final, problems = {}, []
    for pick in plan.experience + plan.projects:
        for i in pick.bullet_idx:
            key = bullet_key(pick.entry, i)
            text = given.pop(key, None)
            if text is None or not str(text).strip():
                final[key] = pick.entry.bullets[i]
                continue
            text = str(text).strip()
            for p in honesty.check_bullet(text, pick.entry.text, matcher, current_guide().banned_openers):
                problems.append(f"{key}: {p}")
            final[key] = text
    for key in given:
        problems.append(f"{key}: not one of the bullets chosen for this job")

    summary = (rewrite.get("summary") or "").strip()
    if summary:
        for p in _summary_problems(summary, facts, matcher):
            problems.append(f"summary: {p}")
    return final, summary, problems


def _summary_problems(summary: str, facts: facts_mod.Facts, matcher: KeywordMatcher) -> list[str]:
    return honesty.check_summary(summary, facts.raw, matcher, current_guide().max_summary_sentences,
                                 [p.name for p in facts.projects])


# --------------------------------------------------------------------------- content and rendering

def _display_title(entry: facts_mod.Entry) -> str:
    return entry.title.replace(": ", " - ")


def _tech_line(entry: facts_mod.Entry, job_kw: set[str], matcher: KeywordMatcher, limit: int = 6) -> str:
    keep = []
    for item in entry.stack:
        kws = matcher.extract(item)
        if any(k not in matcher.can_defend for k in kws):
            continue                     # a learning or gap keyword never goes on the resume
        keep.append((not (set(kws) & job_kw), len(keep), item))
    keep.sort()
    return ", ".join(item for _, _, item in keep[:limit])


def build_content(plan: Plan, facts: facts_mod.Facts, matcher: KeywordMatcher, final: dict, summary: str,
                  layout: dict | None = None) -> dict:
    c = facts.contact
    job_kw = set(plan.job_keywords)
    content = {
        "name": c.get("name", "").upper(),
        "contact": [re.sub(r",\s*USA$", "", c.get("location", "")), c.get("phone", ""), c.get("email", ""),
                    c.get("linkedin", ""), c.get("github", "")],
        "summary": summary,
        "education": [{
            "school": s.name, "location": s.location, "dates": s.dates,
            "degree": f"{s.degree} (GPA: {s.gpa})" if s.gpa else s.degree,
            "coursework": s.coursework,
        } for s in facts.education],
        "experience": [],
        "projects": [],
        "skills": [{"label": label, "value": ", ".join(items)} for label, items in plan.skills],
        "layout": layout or {},
    }
    for pick in plan.experience:
        e = pick.entry
        loc, _, dates = e.meta.partition(". ")
        content["experience"].append({
            "company": e.name, "role": f"{e.subtitle} ({loc})" if loc else e.subtitle,
            "dates": dates.replace(" to ", " - "),
            "bullets": [final[bullet_key(e, i)] for i in pick.bullet_idx],
        })
    for pick in plan.projects:
        e = pick.entry
        content["projects"].append({
            "name": _display_title(e), "tech": _tech_line(e, job_kw, matcher),
            "bullets": [final[bullet_key(e, i)] for i in pick.bullet_idx],
        })
    if DEVELOPMENT_CONCEPTS:
        content["skills"].append({"label": CONCEPTS_LABEL, "value": ", ".join(DEVELOPMENT_CONCEPTS)})
    if plan.learning:
        content["skills"].append({"label": "Learning", "value": ", ".join(plan.learning)})
    return content


def render_docx(content: dict, out: Path) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(content, f)
        tmp = f.name
    try:
        r = subprocess.run(["node", str(LAYOUT_JS), tmp, str(out)], capture_output=True, text=True,
                           cwd=PROJECT_ROOT, timeout=60)
    finally:
        Path(tmp).unlink(missing_ok=True)
    if r.returncode != 0:
        raise TailorError(f"resume_layout.js failed: {r.stderr.strip()[:400]}")


def _gap_slope(content: dict) -> float:
    """Points of extra vertical space per unit of layout gap (see resume_layout.js spacing)."""
    headers = sum(bool(content[k]) for k in ("summary", "education", "experience", "projects", "skills"))
    lr = len(content["education"]) + len(content["experience"]) + len(content["projects"])
    small = sum(len(x["bullets"]) for x in content["experience"] + content["projects"]) + len(content["skills"])
    return (headers + lr / 2 + small / 3) / 20.0


@dataclass
class Rendered:
    pdf: Path
    docx: Path
    converter: str
    check: pdf.PageCheck
    layout: dict
    renders: int


def render_filled(content: dict, workdir: Path, stem: str, max_tries: int = 5) -> Rendered:
    """Render, then raise the layout gap until the page is full but still one page."""
    docx, out = workdir / f"{stem}.docx", workdir / f"{stem}.pdf"
    layout = {"size": 20, "margin": 620, "gap": 0, **content.get("layout", {})}
    renders, best = 0, None
    used = {"last": ""}              # converter that made the most recent (and so the final) PDF

    def go(gap: int):
        nonlocal renders
        layout["gap"] = gap
        render_docx({**content, "layout": dict(layout)}, docx)
        used["last"] = pdf.to_pdf(docx, out)
        renders += 1
        return pdf.check_pages(out)

    chk = go(int(layout["gap"]))
    if not chk.one_page:
        return Rendered(out, docx, used["last"], chk, dict(layout), renders)
    best = (int(layout["gap"]), chk)
    slope = _gap_slope(content)
    for _ in range(max_tries):
        if chk.bottom_gap_pt <= FILL_TARGET_PT + 4:
            break
        step = int((chk.bottom_gap_pt - FILL_TARGET_PT) / slope)
        if step <= 0:
            break
        chk = go(best[0] + step)
        if chk.one_page:
            best = (layout["gap"], chk)
        else:
            # overshot: try half the step once, then settle on the best one-page result
            chk = go(best[0] + step // 2)
            if chk.one_page:
                best = (layout["gap"], chk)
            break
    if layout["gap"] != best[0]:
        chk = go(best[0])
    return Rendered(out, docx, used["last"], chk, dict(layout), renders)


# --------------------------------------------------------------------------- naming, coverage, review

MAX_FILENAME = 80                    # many application sites reject long file names; stay well under 100
_TERM_WORDS = re.compile(r"\b(?:spring|summer|fall|autumn|winter)\b|\b20\d\d\b|\bremote\b|\bundergrad(?:uate)?\b"
                         r"|\bpaid\b|\bunpaid\b|\bterm\b", re.I)
_COMPANY_SUFFIX = re.compile(r"\b(?:inc|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|plc|gmbh|lp|llp|pc)\b\.?",
                             re.I)


def _file_part(text: str, limit: int = 40) -> str:
    """Letters, digits and hyphens joined by single underscores, cut at a word boundary within limit."""
    words = re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", text or "")
    out = ""
    for w in words:
        nxt = f"{out}_{w}" if out else w
        if len(nxt) > limit:
            break
        out = nxt
    return out or (words[0][:limit] if words else "Unknown")


def _short_role(title: str) -> str:
    t = re.sub(r"\(([^)]*)\)", lambda m: "" if _TERM_WORDS.search(m.group(1)) else f" {m.group(1)} ", title or "")
    t = _TERM_WORDS.sub(" ", t)
    t = re.sub(r"\bINTERN\s*-\s*", "Intern ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" -,/&")


def _short_company(company: str) -> str:
    c = re.sub(r"\([^)]*\)", " ", company or "").split(",")[0]
    c = _COMPANY_SUFFIX.sub(" ", c)
    return re.sub(r"\s+", " ", c).strip(" .-&")


def short_job_id(job: sqlite3.Row) -> str:
    """The first 6 characters of the job's id on its source (or Tailorbird's own id)."""
    return _file_part(str(job["external_id"] or job["id"]), 64)[:6]


def resume_filename(facts: facts_mod.Facts, job: sqlite3.Row) -> str:
    """<Name>_<Role>_<Company>_<ShortID>.pdf, at most MAX_FILENAME characters, letters/digits/-/_ only."""
    name = _file_part(facts.contact.get("name", "Resume"), 20)
    short_id = short_job_id(job)
    room = MAX_FILENAME - len(name) - len(short_id) - len(".pdf") - 3      # three underscores
    company = _file_part(_short_company(job["company"]), min(24, room // 2))
    limit = room - len(company)
    role = _file_part(_short_role(job["title"]), limit)
    plain = _file_part(_short_role(re.sub(r"\([^)]*\)", " ", job["title"] or "")), limit)
    if len(_file_part(_short_role(job["title"]), 200)) > limit and plain != "Unknown":
        role = plain                     # a parenthetical that does not fit whole is dropped, not cut in half
    return f"{name}_{role}_{company}_{short_id}.pdf"


def coverage(plan: Plan, content: dict, matcher: KeywordMatcher) -> dict:
    """How many of the job's keywords the finished resume shows (computed, never estimated)."""
    learning_line = next((s["value"] for s in content["skills"] if s["label"] == "Learning"), "")
    body = json.dumps({k: v for k, v in content.items() if k != "skills"}) + " ".join(
        s["value"] for s in content["skills"] if s["label"] != "Learning")
    on_resume = _kw(matcher, body)
    on_learning = _kw(matcher, learning_line)
    total = len(plan.job_keywords)
    shown_cd = [k for k in plan.job_keywords if k in matcher.can_defend and k in on_resume]
    shown_learn = [k for k in plan.job_keywords if k in matcher.learning and k in on_learning]
    missing_cd = [k for k in plan.job_keywords if k in matcher.can_defend and k not in on_resume]
    pct = lambda n: round(100 * n / total, 1) if total else None
    return {"job_keywords": total, "can_defend_shown": shown_cd, "learning_shown": shown_learn,
            "can_defend_missing": missing_cd, "gaps": plan.gaps,
            "match_pct": pct(len(shown_cd) + len(shown_learn)), "can_defend_pct": pct(len(shown_cd)),
            "learning_pct": pct(len(shown_learn))}


def _word_diff(before: str, after: str) -> str:
    a, b = before.split(), after.split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op == "equal":
            out.append(" ".join(a[i1:i2]))
        if op in ("delete", "replace"):
            out.append("~~" + " ".join(a[i1:i2]) + "~~")
        if op in ("insert", "replace"):
            out.append("**" + " ".join(b[j1:j2]) + "**")
    return " ".join(out)


def review_markdown(plan: Plan, final: dict, summary: str, cov: dict, rendered: Rendered, pdf_name: str) -> str:
    job = plan.job
    lines = [f"# Resume review: {job['company']}: {job['title']}", "",
             f"- PDF: {pdf_name}",
             f"- Converter: {rendered.converter}",
             f"- Pages: {rendered.check.pages}; blank space above bottom margin: {rendered.check.bottom_gap_pt} pt "
             f"({'full page' if rendered.check.full_page else 'NOT full: check'}); layout {rendered.layout}",
             f"- Keyword match on the resume: {cov['match_pct']}% "
             f"(can_defend {cov['can_defend_pct']}%, learning {cov['learning_pct']}%) of {cov['job_keywords']} "
             "job keywords",
             f"- True gaps (not on resume, see learn queue): {', '.join(cov['gaps']) or 'none'}",
             *[f"- {n}" for n in plan.notes],
             f"- Projects chosen: {', '.join(p.entry.name for p in plan.projects)}",
             f"- can_defend keywords the job wants that are still missing: "
             f"{', '.join(cov['can_defend_missing']) or 'none'}", "",
             "## Bullets: before (facts.md) and after", "",
             "Removed words are ~~struck~~, added words are **bold**. Every changed bullet passed the honesty check.",
             ""]
    if summary:
        lines += ["**Summary:** " + summary, ""]
    for pick in plan.experience + plan.projects:
        lines.append(f"### {pick.entry.title}")
        lines.append("")
        for i in pick.bullet_idx:
            key = bullet_key(pick.entry, i)
            before, after = pick.entry.bullets[i], final[key]
            if before == after:
                lines.append(f"- `{key}` unchanged: {after}")
            else:
                lines.append(f"- `{key}` {_word_diff(before, after)}")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- commands

def _job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise TailorError(f"No job with id {job_id}")
    if row["status"] == "skipped":
        raise TailorError(f"Job {job_id} was skipped ({row['skip_reason'] or row['eligibility_reason']})")
    if row["status"] in ("approved", "applied"):
        raise TailorError(f"Job {job_id} is already {row['status']}; it is never tailored again")
    return row


def write_brief(conn: sqlite3.Connection, job_id: int, facts: facts_mod.Facts, matcher: KeywordMatcher,
                out_dir: Path = TAILOR_DIR) -> Path:
    job = _job(conn, job_id)
    plan = make_plan(job, facts, matcher)
    d = out_dir / str(job_id)
    d.mkdir(parents=True, exist_ok=True)
    lines = [f"# Tailoring brief: {job['company']}: {job['title']} (job {job_id})", "",
             f"Job keywords in can_defend (may go in bullets): "
             f"{', '.join(k for k in plan.job_keywords if k in matcher.can_defend) or 'none'}",
             f"Job keywords in learning (Learning line only): {', '.join(plan.learning) or 'none'}",
             f"True gaps (never on the resume): {', '.join(plan.gaps) or 'none'}", "",
             "Rules: rewrite each bullet to mirror the posting's wording, STAR style, one or two lines "
             f"(max {honesty.MAX_BULLET_CHARS} characters). Use only numbers, tools and claims from that bullet's "
             "own section below. No em dashes, no double spaces. Leave a bullet empty to keep the original.", ""]
    skeleton = {"job_id": job_id, "summary": "", "bullets": {}}
    for pick in plan.experience + plan.projects:
        e = pick.entry
        lines += [f"## {e.title}", "", "Section facts (the only source for this section's bullets):", "```",
                  e.text, "```", "", "Chosen bullets:"]
        for i in pick.bullet_idx:
            key = bullet_key(e, i)
            lines.append(f"- `{key}`: {e.bullets[i]}")
            skeleton["bullets"][key] = ""
        lines.append("")
    lines += ["## Posting", "", (job["description"] or "")[:6000]]
    (d / "brief.md").write_text("\n".join(lines))
    rw = d / "rewrite.json"
    if not rw.exists():
        rw.write_text(json.dumps(skeleton, indent=2) + "\n")
    return d / "brief.md"


def measure(content: dict, workdir: Path, stem: str) -> pdf.PageCheck:
    """One render with no extra spacing: how much room is left?"""
    docx, out = workdir / f"{stem}_m.docx", workdir / f"{stem}_m.pdf"
    render_docx({**content, "layout": {**content.get("layout", {}), "gap": 0}}, docx)
    pdf.to_pdf(docx, out)
    return pdf.check_pages(out)


def _limits(facts: facts_mod.Facts) -> tuple[int, int]:
    max_exp = max((len(e.usable_bullets) for e in facts.experience), default=0)
    n_proj = sum(len(p.usable_bullets) >= BULLETS_PER_PROJECT for p in facts.projects)
    return max_exp, n_proj


def fit_size(job: sqlite3.Row, facts: facts_mod.Facts, matcher: KeywordMatcher, rewrite: dict | None,
             workdir: Path, stem: str, start: tuple[int, int] = (EXPERIENCE_BULLETS, N_PROJECTS)
             ) -> tuple[tuple[int, int], list[str]]:
    """Choose (experience bullets, projects) so the page is nearly full before any spacing is added.

    Too long: drop to 2 experience bullets. Gap over LARGE_GAP_PT (about 3 lines): add a real bullet or
    project from facts.md (a project first when the gap is 5+ lines), keeping it if it still fits."""
    max_exp, n_proj = _limits(facts)
    exp, n = min(start[0], max_exp), min(start[1], n_proj)
    notes: list[str] = []

    def check(e, k):
        plan = make_plan(job, facts, matcher, experience_bullets=e, n_projects=k)
        final, summary, _ = apply_rewrites(plan, facts, matcher, rewrite)
        return measure(build_content(plan, facts, matcher, final, summary), workdir, stem)

    chk = check(exp, n)
    while not chk.one_page and exp > 2:
        exp -= 1
        notes.append(f"dropped to {exp} experience bullets to fit one page")
        chk = check(exp, n)
    tried: set[tuple[int, int]] = set()
    while chk.one_page and chk.bottom_gap_pt > LARGE_GAP_PT:
        options = [("project", (exp, n + 1)), ("bullet", (exp + 1, n))]
        if chk.bottom_gap_pt < 5 * LINE_PT:
            options.reverse()
        options = [(kind, size) for kind, size in options
                   if size not in tried and size[0] <= max_exp and size[1] <= n_proj]
        if not options:
            notes.append(f"{chk.bottom_gap_pt} pt gap left: "
                         + ("no extra bullet or project fits" if tried else "facts.md has nothing more to add"))
            break
        kind, size = options[0]
        tried.add(size)
        new = check(*size)
        if new.one_page:
            exp, n = size
            notes.append(f"added a {'project' if kind == 'project' else 'experience bullet'} "
                         f"({chk.bottom_gap_pt} pt gap before)")
            chk = new
    return (exp, n), notes


def build(conn: sqlite3.Connection, job_id: int, facts: facts_mod.Facts, matcher: KeywordMatcher,
          rewrite: dict | None = None, out_dir: Path = RESUMES_DIR, size: tuple[int, int] | None = None,
          fill_notes: list[str] | None = None, keep_tailored_at: bool = False) -> dict:
    job = _job(conn, job_id)
    pdf_name = resume_filename(facts, job)
    stem = Path(pdf_name).stem
    fill_notes = list(fill_notes or [])
    with tempfile.TemporaryDirectory() as tmp:
        if size is None:
            plan = make_plan(job, facts, matcher)
            _, _, problems = apply_rewrites(plan, facts, matcher, rewrite)
            if problems:
                raise TailorError("Honesty check failed, no resume built:\n  " + "\n  ".join(problems))
            size, more = fit_size(job, facts, matcher, rewrite, Path(tmp), stem)
            fill_notes += more
        trimmed = compact = False
        while True:
            plan = make_plan(job, facts, matcher, experience_bullets=size[0], n_projects=size[1])
            if compact:
                compact_skills(plan)
            if trimmed and rewrite:
                # Rewrites for bullets the trim removed were already checked on the first pass: drop them.
                keep = {bullet_key(p.entry, i) for p in plan.experience + plan.projects for i in p.bullet_idx}
                rewrite = {**rewrite, "bullets": {k: v for k, v in (rewrite.get("bullets") or {}).items()
                                                  if k in keep}}
            final, summary, problems = apply_rewrites(plan, facts, matcher, rewrite)
            if problems:
                raise TailorError("Honesty check failed, no resume built:\n  " + "\n  ".join(problems))
            content = build_content(plan, facts, matcher, final, summary)
            rendered = render_filled(content, Path(tmp), stem)
            if rendered.check.one_page:
                break
            if size[1] > N_PROJECTS:                 # rewrites came out longer: undo an added project first
                size = (size[0], size[1] - 1)
            elif size[0] > 2:
                size = (size[0] - 1, size[1])
            elif not compact:
                compact = trimmed = True
                fill_notes.append(f"kept only the job's skills plus {COMPACT_FILLER} others per skills line "
                                  "to fit one page")
                continue
            else:
                raise TailorError(f"Resume does not fit on one page ({rendered.check.pages} pages)")
            trimmed = True
            fill_notes.append(f"trimmed to {size[0]} experience bullets and {size[1]} projects to fit one page")
        plan.notes += [f"Page fill: {n}" for n in fill_notes] or ["Page fill: spacing only"]
        out_dir.mkdir(parents=True, exist_ok=True)
        final_pdf = out_dir / pdf_name
        shutil.copyfile(rendered.pdf, final_pdf)
        shutil.copyfile(rendered.docx, final_pdf.with_suffix(".docx"))
    content["layout"] = rendered.layout
    cov = coverage(plan, content, matcher)
    review = final_pdf.with_suffix(".review.md")
    review.write_text(review_markdown(plan, final, summary, cov, rendered, pdf_name))
    log.info("Resume for job %s made with %s: %s", job_id, rendered.converter, final_pdf.name)

    notes = {"converter": rendered.converter, "pages": rendered.check.pages, "fill": fill_notes,
             "size": {"experience_bullets": size[0], "projects": size[1]},
             "bottom_gap_pt": rendered.check.bottom_gap_pt, "full_page": rendered.check.full_page,
             "layout": rendered.layout, "coverage": cov, "review": str(review),
             "tailored_at": targets.now().isoformat(timespec="seconds")}
    if keep_tailored_at:          # a rebuild is the same resume made again: it keeps the day it was first made
        old = conn.execute("SELECT notes FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        first = json.loads(old[0]).get("tailored_at") if old and old[0] else None
        if first:
            notes["tailored_at"] = first
            notes["rebuilt_at"] = targets.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO applications (job_id, resume_path, status, notes) VALUES (?, ?, 'tailored', ?) "
        "ON CONFLICT(job_id) DO UPDATE SET resume_path = excluded.resume_path, notes = excluded.notes "
        "WHERE applications.status = 'tailored'",
        (job_id, str(final_pdf), json.dumps(notes)))
    conn.execute("UPDATE jobs SET status = 'tailored' WHERE id = ? AND status = 'new'", (job_id,))
    from tailorbird.applications import RETAILOR_FLAG
    flags = [x for x in json.loads(job["review_flags"] or "[]") if x != RETAILOR_FLAG]
    conn.execute("UPDATE jobs SET review_flags = ? WHERE id = ?", (json.dumps(flags) if flags else None, job_id))
    conn.commit()
    return {"pdf": final_pdf, "review": review, **notes}


def summary_facts(facts: facts_mod.Facts) -> str:
    """A short list of facts the summary may draw on (it is still checked against all of facts.md)."""
    parts = [f"{s.degree}, {s.name}, {s.dates}" for s in facts.education[:1]]
    m = re.search(r"Strongest areas:\s*(.+)", facts.raw)
    if m:
        parts.append("Strongest areas: " + m.group(1).strip())
    parts += [f"{e.subtitle} at {e.name}" for e in facts.experience]
    parts += [f"{e.name} ({', '.join(e.stack)})" for e in facts.projects if e.usable_bullets]
    return "; ".join(parts)


def auto(conn: sqlite3.Connection, job_id: int, facts: facts_mod.Facts, matcher: KeywordMatcher,
         call=None, out_dir: Path = RESUMES_DIR, tailor_dir: Path = TAILOR_DIR) -> dict:
    """Rewrite with Claude Code, check, and build. Raises TailorFlagged if rewrites keep failing."""
    job = _job(conn, job_id)
    write_brief(conn, job_id, facts, matcher, out_dir=tailor_dir)
    with tempfile.TemporaryDirectory() as tmp:
        size, fill_notes = fit_size(job, facts, matcher, None, Path(tmp), f"job{job_id}")
    plan = make_plan(job, facts, matcher, experience_bullets=size[0], n_projects=size[1])
    items = [(bullet_key(p.entry, i), p.entry.text, p.entry.bullets[i])
             for p in plan.experience + plan.projects for i in p.bullet_idx]
    keywords = [k for k in plan.job_keywords if k in matcher.can_defend]
    g = current_guide()
    res = rewriter.rewrite_job(
        job["title"], job["company"], keywords, job["description"] or "", items, summary_facts(facts),
        bullet_check=lambda text, sec: honesty.check_bullet(text, sec, matcher, g.banned_openers),
        summary_check=lambda text: _summary_problems(text, facts, matcher),
        rules=rewriter.rules_text(g.section("Bullet style"), g.section("Summary")),
        **({"call": call} if call else {}))
    d = tailor_dir / str(job_id)
    (d / "rewrite.json").write_text(json.dumps({"job_id": job_id, **res.rewrite}, indent=2) + "\n")
    if not res.ok:
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in res.failed.items())
        (d / "flagged.json").write_text(json.dumps({"tries": res.tries, "failed": res.failed}, indent=2) + "\n")
        raise TailorFlagged(f"honesty check still failing after {res.tries} tries ({detail})")
    (d / "flagged.json").unlink(missing_ok=True)
    out = build(conn, job_id, facts, matcher, res.rewrite, out_dir=out_dir, size=size, fill_notes=fill_notes)
    out["tries"] = res.tries
    return out


def run_top(conn: sqlite3.Connection, n: int, facts: facts_mod.Facts, matcher: KeywordMatcher,
            call=None, out_dir: Path = RESUMES_DIR, tailor_dir: Path = TAILOR_DIR,
            reports_dir: Path = REPORTS_DIR, by_deadline: bool = False,
            job_ids: list[int] | None = None) -> tuple[list[dict], Path]:
    """Tailor the n best open jobs (pipeline.ranked: your first-priority term first). One failure never stops the rest.

    by_deadline: same n jobs, but worked on soonest deadline first (jobs with no deadline last).
    job_ids: tailor exactly these jobs, in this order, instead of the top n (re-tailors already tailored ones).
    """
    from datetime import date
    rows = []
    if job_ids:
        jobs = [_job(conn, j) for j in job_ids]
    else:
        from tailorbird.applications import needs_retailor
        everything = ranked(conn)
        redo = sorted([j for j in everything if needs_retailor(j)], key=lambda j: j["deadline"] or "9999")
        jobs = (redo + [j for j in everything if not needs_retailor(j)])[:n]   # re-tailors first, soonest deadline
        if by_deadline:
            jobs = sorted(jobs, key=lambda j: j["deadline"] or "9999")
    paused = False
    for job in jobs:
        if paused:
            rows.append({"id": job["id"], "company": job["company"], "title": job["title"], "term": "",
                         "deadline": job["deadline"] or "", "match": None, "gaps": [], "converter": "", "path": "",
                         "error": "WAITING: Claude usage limit", "tries": None, "fill": []})
            continue
        st = json.loads(job["structured_json"] or "{}")
        row = {"id": job["id"], "company": job["company"], "title": job["title"],
               "term": st.get("work_term", "") if "search)" not in str(st.get("work_term", "")) else "",
               "deadline": job["deadline"] or "", "match": None, "gaps": [], "converter": "", "path": "",
               "error": "", "tries": None, "fill": []}
        log.info("Tailoring job %s: %s: %s", job["id"], job["company"], job["title"])
        try:
            out = auto(conn, job["id"], facts, matcher, call=call, out_dir=out_dir, tailor_dir=tailor_dir)
            cov = out["coverage"]
            row.update(match=cov["match_pct"], gaps=cov["gaps"], converter=out["converter"],
                       path=str(out["pdf"]), tries=out["tries"],
                       fill=out.get("fill") or [])
            print(f"DONE job {job['id']} ({job['company']}): {out['pdf']}", flush=True)
            if not out["full_page"]:
                row["error"] = f"built, but page not full ({out['bottom_gap_pt']} pt gap)"
        except TailorFlagged as e:
            row["error"] = f"FLAGGED: {e}"
            log.error("Job %s flagged: %s", job["id"], e)
        except rewriter.UsageLimitError as e:
            # Not this job's fault: it stays open, and so do the rest. A later run picks them up.
            paused = True
            row["error"] = "WAITING: Claude usage limit"
            log.warning("Claude usage limit reached at job %s; tailoring paused (%s)", job["id"], e)
        except (TailorError, rewriter.RewriteError, pdf.ConversionError) as e:
            row["error"] = f"FAILED: {e}"
            log.error("Job %s failed: %s", job["id"], e)
        rows.append(row)

    lines = [f"# Tailoring run: {targets.today().isoformat()}", "",
             "| # | Company | Role | Term | Deadline | Match | True gaps | Converter | Page fill | File | Problem |",
             "|---:|---|---|---|---|---:|---|---|---|---|---|"]
    cell = lambda t: str(t).replace("|", "/").replace("\n", " ")
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {cell(r['company'])} | {cell(r['title'])} | {r['term']} | {r['deadline']} | "
                     f"{'' if r['match'] is None else str(r['match']) + '%'} | {cell(', '.join(r['gaps']) or 'none')} | "
                     f"{r['converter']} | {cell('; '.join(r['fill']) or ('spacing only' if r['path'] else ''))} | {Path(r['path']).name if r['path'] else ''} | {cell(r['error'])} |")
    waiting = [r["id"] for r in rows if r["error"].startswith("WAITING")]
    if waiting:
        USAGE_PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
        USAGE_PAUSE_FILE.write_text(json.dumps({"at": targets.now().isoformat(timespec="seconds"),
                                                "waiting": waiting}, indent=1) + "\n")
    elif job_ids is not None or n:
        USAGE_PAUSE_FILE.unlink(missing_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    report = reports_dir / f"tailor_{targets.today().isoformat()}.md"
    report.write_text("\n".join(lines) + "\n")
    return rows, report


def rebuild(conn: sqlite3.Connection, facts: facts_mod.Facts, matcher: KeywordMatcher,
            job_ids: list[int] | None = None, out_dir: Path = RESUMES_DIR,
            tailor_dir: Path = TAILOR_DIR) -> list[tuple[int, str, str]]:
    """Rebuild tailored resumes from their saved rewrites (no Claude calls), keeping each one's page size.

    Returns (job_id, "ok" | "failed" | "skipped", detail). Jobs that are approved or submitted are never touched."""
    if not job_ids:
        job_ids = [r[0] for r in conn.execute("SELECT id FROM jobs WHERE status = 'tailored' ORDER BY id")]
    results = []
    for job_id in job_ids:
        path = tailor_dir / str(job_id) / "rewrite.json"
        app = conn.execute("SELECT notes FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        if not path.exists():
            results.append((job_id, "skipped", "no saved rewrite"))
            continue
        try:
            notes = json.loads(app[0]) if app and app[0] else {}
            sz = notes.get("size") or {}
            size = (sz["experience_bullets"], sz["projects"]) if sz else None
            rewrite = json.loads(path.read_text())
            if size:
                # Rewrites for bullets the original build trimmed off the page are not on it: leave them out.
                plan = make_plan(_job(conn, job_id), facts, matcher, experience_bullets=size[0], n_projects=size[1])
                keep = {bullet_key(p.entry, i) for p in plan.experience + plan.projects for i in p.bullet_idx}
                rewrite["bullets"] = {k: v for k, v in (rewrite.get("bullets") or {}).items() if k in keep}
            out = build(conn, job_id, facts, matcher, rewrite, out_dir=out_dir, size=size, keep_tailored_at=True)
            results.append((job_id, "ok", f"{out['pdf'].name} ({out['converter']}, "
                                          f"{out['bottom_gap_pt']} pt gap)"))
        except (TailorError, pdf.ConversionError, KeyError, json.JSONDecodeError) as e:
            results.append((job_id, "failed", str(e).replace("\n", " ")))
            log.error("Job %s not rebuilt: %s", job_id, e)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tailorbird.tailor", description=__doc__.split("\n\n")[0])
    ap.add_argument("--top", type=int, help="tailor the N best open jobs automatically (first-priority term first)")
    ap.add_argument("--by-deadline", action="store_true", help="with --top: work on the soonest deadline first")
    ap.add_argument("--prefer", help="comma-separated project names or keys to include on every resume, "
                                     "e.g. \"My Project\"")
    ap.add_argument("--jobs", help="comma-separated job ids to tailor in this order (re-tailors if already done)")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("brief", help="choose bullets and write a brief + rewrite file for one job")
    b.add_argument("job_id", type=int)
    a = sub.add_parser("auto", help="rewrite with Claude Code, check and build one job")
    a.add_argument("job_id", type=int)
    rb = sub.add_parser("rebuild", help="rebuild tailored resumes from saved rewrites (no Claude calls)")
    rb.add_argument("job_ids", type=int, nargs="*", help="default: every job with status 'tailored'")
    bd = sub.add_parser("build", help="check rewrites and build the PDF for one job")
    bd.add_argument("job_id", type=int)
    bd.add_argument("--rewrite", type=Path, help="rewrite JSON (default: data/tailor/<job_id>/rewrite.json if present)")
    args = ap.parse_args(argv)
    if not args.top and not args.jobs and not args.cmd:
        ap.error("give --top N or a command (brief, auto, build)")

    setup_logging()
    conn = init_db()
    facts = facts_mod.load()
    if args.prefer:
        wanted = {facts_mod.slug(x) for x in args.prefer.split(",") if x.strip()}
        known = {p.key for p in facts.projects}
        missing = wanted - known
        if missing:
            ap.error(f"--prefer: no project {', '.join(sorted(missing))} in facts.md")
        PREFER.update(wanted)
    matcher = KeywordMatcher(SKILLS_PATH)
    try:
        if args.top or args.jobs:
            ids = [int(x) for x in args.jobs.split(",")] if args.jobs else None
            rows, report = run_top(conn, args.top or 0, facts, matcher, by_deadline=args.by_deadline, job_ids=ids)
            print(report.read_text())
            print(f"Report: {report}")
            if any(r["error"].startswith("WAITING") for r in rows):
                waiting = sum(r["error"].startswith("WAITING") for r in rows)
                print(f"Claude usage limit reached: {waiting} job(s) still waiting; a later run resumes them.")
                return EXIT_USAGE_LIMIT
            return 0 if all(not r["error"].startswith(("FAILED", "FLAGGED")) for r in rows) else 1
        if args.cmd == "rebuild":
            res = rebuild(conn, facts, matcher, args.job_ids or None)
            for job_id, state, detail in res:
                print(f"{job_id}\t{state}\t{detail}")
            return 0 if all(s != "failed" for _, s, _ in res) else 1
        if args.cmd == "brief":
            print(write_brief(conn, args.job_id, facts, matcher))
            return 0
        if args.cmd == "auto":
            res = auto(conn, args.job_id, facts, matcher)
        else:
            path = args.rewrite or (TAILOR_DIR / str(args.job_id) / "rewrite.json")
            rewrite = json.loads(path.read_text()) if path.exists() else None
            res = build(conn, args.job_id, facts, matcher, rewrite)
        cov = res["coverage"]
        print(f"PDF: {res['pdf']}\nReview: {res['review']}\nConverter: {res['converter']}; pages {res['pages']}; "
              f"bottom gap {res['bottom_gap_pt']} pt ({'full' if res['full_page'] else 'NOT full'}); "
              f"match {cov['match_pct']}% (can_defend {cov['can_defend_pct']}%, learning {cov['learning_pct']}%)")
        return 0
    except (TailorError, rewriter.RewriteError, pdf.ConversionError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
