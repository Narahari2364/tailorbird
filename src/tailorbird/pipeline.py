"""Run every new job through: target filter -> eligibility filter -> keyword match -> DB."""

from __future__ import annotations

import json
import re
import logging
import sqlite3

from tailorbird import targets
from tailorbird.filters import _terms, check_eligibility, check_structured, check_target
from tailorbird.keywords import KeywordMatcher
from tailorbird.models import Known, RawJob, title_key

log = logging.getLogger(__name__)


def load_known(conn: sqlite3.Connection) -> Known:
    k = Known()
    for row in conn.execute("SELECT source, external_id, url, company, title FROM jobs"):
        k.urls.add(row["url"])
        if row["company"] and row["title"]:
            k.titles.add(title_key(row["company"], row["title"]))
        if row["external_id"]:
            k.ids.add((row["source"], str(row["external_id"])))
    return k


MIN_KEYWORDS = 5   # below this, a match % is too noisy to rank on


def apply_match(row: dict, m, flags: list[str], has_description: bool = True) -> None:
    row.update(match_can_defend=m.pct_can_defend, match_learning=m.pct_learning,
               match_projected=m.pct_projected, true_gaps=json.dumps(m.true_gaps), keyword_count=len(m.keywords))
    if not m.keywords and has_description:
        flags.append("No technical keywords found in description")
    elif 0 < len(m.keywords) < MIN_KEYWORDS:
        flags.append(f"Only {len(m.keywords)} keywords; match % unreliable")


def combine_eligibility(text, struct):
    """A skip from either wins; then a 'review' from either; otherwise eligible. Flags are merged."""
    if struct is None:
        return text
    for r in (struct, text):
        if not r.keep:
            return r
    flags = struct.flags + text.flags
    for r in (struct, text):
        if r.eligibility_status == "review":
            r.flags = flags
            return r
    best = struct if struct.eligibility_reason else text
    best.flags = flags
    return best


def process(conn: sqlite3.Connection, job: RawJob, matcher: KeywordMatcher, known: Known) -> dict | None:
    """Classify and store one job. Returns the stored row as a dict, or None if it was a duplicate."""
    if known.has(job.source, job.url, job.external_id):
        return None

    row = {
        "source": job.source, "external_id": job.external_id, "company": job.company.strip(),
        "title": job.title.strip(), "url": job.url, "ats": job.ats, "location": job.location,
        "posted_date": job.posted_date, "deadline": job.deadline,
        "application_method": job.application_method, "easy_apply": int(job.easy_apply),
        "description": job.description, "status": "new", "skip_reason": None,
        "eligibility_status": None, "eligibility_reason": None, "review_flags": None,
        "match_can_defend": None, "match_learning": None, "match_projected": None, "true_gaps": None,
        "keyword_count": None, "structured_json": json.dumps(job.structured) if job.structured else None,
    }
    flags: list[str] = []

    st = job.structured or {}
    target = None if st.get("title_only_skip") else check_target(
        job.title, job.description, term=st.get("work_term"), job_type=st.get("job_type"))
    if target is None:
        row.update(status="skipped", skip_reason=st["title_only_skip"])
    elif not target.keep:
        row.update(status="skipped", skip_reason=target.skip_reason)
    else:
        flags += target.flags
        elig = combine_eligibility(check_eligibility(job.title, job.description, job.company), check_structured(st))
        row.update(eligibility_status=elig.eligibility_status, eligibility_reason=elig.eligibility_reason)
        if not elig.keep:
            row.update(status="skipped", skip_reason=elig.skip_reason)
        else:
            flags += elig.flags
            if elig.eligibility_status == "review":
                flags.append(f"Eligibility: {elig.eligibility_reason}")
            if not (job.description or "").strip():
                flags.append("No description; match not computed")
            m = matcher.match(f"{job.title}\n{job.description}")
            apply_match(row, m, flags, has_description=bool((job.description or "").strip()))
    if job.easy_apply:
        flags.append("LinkedIn Easy Apply only")
    row["review_flags"] = json.dumps(flags) if flags else None

    cols = ", ".join(row)
    cur = conn.execute(f"INSERT OR IGNORE INTO jobs ({cols}) VALUES ({', '.join('?' * len(row))})",
                       list(row.values()))
    if cur.rowcount == 0:
        return None
    conn.commit()
    known.urls.add(job.url)
    if job.company and job.title:
        known.titles.add(title_key(job.company, job.title))
    if job.external_id:
        known.ids.add((job.source, str(job.external_id)))
    row["id"] = cur.lastrowid
    return row


def term_group(row) -> int:
    """Index of the job's term in config/targets.json "terms" (0 = your top priority); len(terms) = unknown."""
    wanted, yr = targets.seasons(), str(targets.year())
    unknown = len(wanted)
    st = json.loads(row["structured_json"] or "{}")
    term = str(st.get("work_term") or "")
    if term:
        t = term.lower()
        for i, season in enumerate(wanted):
            if yr in t and season in t:
                return i
        return unknown
    seasons = {s for s, y in _terms(f"{row['title'] or ''}\n{row['description'] or ''}") if y == int(yr)}
    if len(seasons) == 1 and next(iter(seasons)) in wanted:
        return wanted.index(next(iter(seasons)))
    return unknown


# Fit score (0 to about 100) used for ranking within a term.
FIT_WEIGHT_MATCH = 0.55            # projected match %
FIT_WEIGHT_EVIDENCE = 0.30         # keywords matched, capped: more keywords = stronger evidence
EVIDENCE_CAP = 15
TITLE_BONUS = 15                   # core titles: software, data, analytics, AI, ML, full stack, backend
SPECIALTY_PENALTY = 25             # specialty titles, unless the posting names 5+ can_defend skills
SPECIALTY_MIN_SKILLS = 5

_CORE_TITLE_CS = re.compile(r"\b(?:AI|ML)\b")
_SPECIALTY_TITLE = re.compile(
    r"\b(?:SCADA|PLC|broadcast\w*|earth science|ocean\w*|geo(?:logy|science|spatial)|GIS|climate|environment\w*|"
    r"biolog\w*|chemi\w*|clinical|laborator\w*|lab|policy|marketing|coordinator|manufacturing|drug|controls?|"
    r"robotics?|firmware|catalysis|reactor|research associate)\b", re.I)


def can_defend_count(row) -> int:
    kw, cd = row["keyword_count"] or 0, row["match_can_defend"] or 0
    return round(cd * kw / 100)


def title_adjustment(row) -> int:
    title = row["title"] or ""
    core = bool(re.search(r"\b(?:software|data|analytic\w*|full[\s-]?stack|back[\s-]?end|machine learning)\b",
                          title, re.I) or _CORE_TITLE_CS.search(title))
    if _SPECIALTY_TITLE.search(title) and can_defend_count(row) < SPECIALTY_MIN_SKILLS:
        return -SPECIALTY_PENALTY
    return TITLE_BONUS if core else 0


def fit_score(row) -> float:
    """55% match (scaled down when fewer than MIN_KEYWORDS keywords back it) + 30% evidence + title adjustment."""
    proj = row["match_projected"] or 0
    kw = row["keyword_count"] or 0
    confidence = min(kw, MIN_KEYWORDS) / MIN_KEYWORDS
    evidence = min(kw, EVIDENCE_CAP) / EVIDENCE_CAP * 100
    return round(FIT_WEIGHT_MATCH * proj * confidence + FIT_WEIGHT_EVIDENCE * evidence + title_adjustment(row), 1)


def rank_key(row):
    """Terms in your priority order (config/targets.json), then unknown. Within each: fit score (match %, keywords matched,
    title relevance), then most keywords matched, then newest."""
    return (term_group(row), -fit_score(row), -(row["keyword_count"] or 0),
            row["posted_date"] is None, _neg_date(row["posted_date"]), -row["id"])


def _neg_date(d) -> str:
    # newest first: invert the ISO date characters so a plain ascending sort puts later dates first
    return "".join(chr(255 - ord(c)) for c in (d or ""))


def ranked(conn: sqlite3.Connection, limit: int | None = None, today: str | None = None) -> list[sqlite3.Row]:
    """Open (status 'new') jobs in priority order (see rank_key). Jobs whose deadline has passed are left out."""
    from datetime import date
    today = today or targets.today().isoformat()
    rows = conn.execute("SELECT * FROM jobs WHERE status = 'new' AND (deadline IS NULL OR deadline = '' "
                        "OR deadline >= ?)", (today,)).fetchall()
    rows = sorted(rows, key=rank_key)
    return rows[:limit] if limit else rows


def apply_updates(conn: sqlite3.Connection, updates: dict) -> int:
    """Fill in structured fields (e.g. the work term) on known jobs where the value is still unknown."""
    n = 0
    for (source, ext_id), patch in updates.items():
        row = conn.execute("SELECT id, structured_json FROM jobs WHERE source=? AND external_id=?",
                           (source, str(ext_id))).fetchone()
        if not row:
            continue
        st = json.loads(row["structured_json"] or "{}")
        changed = False
        for k, v in patch.items():
            if v and not st.get(k):
                st[k] = v
                changed = True
        if changed:
            conn.execute("UPDATE jobs SET structured_json=? WHERE id=?", (json.dumps(st), row["id"]))
            n += 1
    conn.commit()
    return n
