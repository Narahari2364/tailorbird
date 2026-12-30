"""Strong matches: which jobs get a tailored resume and appear under "New matches" in the review app.

Strong matches fill the day first; if fewer than DAILY_MIN are ready by the 6 PM run, a "Good matches" tier
(fit 70-79, 6+ matched keywords, clean eligibility) fills up to DAILY_TAILOR.

A strong match is an open job (any source) with fit 80+, 6+ matched keywords (in can_defend or learning), a
software, data or AI role title, a deadline that has not passed, eligibility "eligible" or "review" (review
notes are shown on the card), and no "Field unclear" flag. Hard eligibility failures (citizenship, clearance,
ITAR/export control, no sponsorship, degree level, graduation date) are skipped earlier by the filters.
The thresholds and the daily target come from config/targets.json.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date

from tailorbird import targets
from tailorbird.pipeline import fit_score, rank_key

log = logging.getLogger(__name__)

_T = targets.load()
MIN_FIT = _T["min_fit"]
MIN_GOOD_FIT = _T["min_good_fit"]          # "Good matches" tier: used only to fill the day up to the target
MIN_MATCHED = _T["min_matched_keywords"]
DAILY_TAILOR = _T["daily_target"]          # resumes tailored per day at most (the daily target)
DAILY_MIN = _T["daily_minimum"]            # below this, later runs keep going (and, from 6 PM, the good tier joins)
AUTO_SKIP = "Auto-skip: "          # rule-based: re-judged on every reprocess (reprocess.reopen_auto_skips)

_ROLE_TYPES = [
    ("ai", re.compile(r"\b(AI|ML|LLM|NLP|machine learning|deep learning|artificial intelligence|computer vision|"
                      r"generative)\b", re.I)),
    ("data", re.compile(r"\b(data|analytics?|analyst|business intelligence|BI)\b", re.I)),
    ("software", re.compile(r"\b(software|developer|full[\s-]?stack|back[\s-]?end|front[\s-]?end|web|SWE|"
                            r"programmer|application engineer\w*)\b", re.I)),
]


def role_type(title: str) -> str | None:
    for name, rx in _ROLE_TYPES:
        if rx.search(title or ""):
            return name
    return None


def matched_keywords(row) -> int:
    return round((row["match_projected"] or 0) * (row["keyword_count"] or 0) / 100)


def tier_of(row) -> str:
    return "good" if ("match_tier" in row.keys() and row["match_tier"] == "good") else "strong"


def problems(row, today: str | None = None, tier: str | None = None) -> list[str]:
    """Why this job is not a match of its tier. Empty = a match.

    strong (default): fit 80+, eligibility eligible or review.
    good: fit 70+ (the fill-up tier below strong), eligibility must be clean ('eligible')."""
    today = today or targets.today().isoformat()
    tier = tier or tier_of(row)
    p = []
    if row["deadline"] and row["deadline"] < today:
        p.append("deadline passed")
    fit = fit_score(row)
    floor = MIN_GOOD_FIT if tier == "good" else MIN_FIT
    if fit < floor:
        p.append(f"fit {fit:.1f} < {floor}")
    if matched_keywords(row) < MIN_MATCHED:
        p.append(f"{matched_keywords(row)} matched keywords < {MIN_MATCHED}")
    if not role_type(row["title"]):
        p.append("role type not software, data or AI")
    allowed = ("eligible",) if tier == "good" else ("eligible", "review")
    if row["eligibility_status"] not in allowed:
        p.append(f"eligibility {row['eligibility_status'] or 'not checked'}")
    if any(f.startswith("Field unclear") for f in json.loads(row["review_flags"] or "[]")):
        p.append("field unclear")
    return p


def eligibility_notes(row) -> list[str]:
    """What the card shows under eligibility: the review flags and, for 'review' jobs, the reason."""
    notes = [f for f in json.loads(row["review_flags"] or "[]") if not f.startswith("Field unclear")]
    if row["eligibility_status"] == "review" and row["eligibility_reason"] and row["eligibility_reason"] not in notes:
        notes.insert(0, row["eligibility_reason"])
    return notes


def _order(rows):
    return sorted(rows, key=rank_key)


def tailor_queue(conn: sqlite3.Connection, limit: int = DAILY_TAILOR, today: str | None = None) -> list[int]:
    """Untailored strong matches, best first (your first-priority term, then by fit, keywords, newest)."""
    rows = conn.execute("SELECT * FROM jobs WHERE status = 'new' AND match_tier IS NULL").fetchall()
    return [r["id"] for r in _order(rows) if not problems(r, today, "strong")][:limit]


def good_queue(conn: sqlite3.Connection, limit: int, today: str | None = None) -> list[int]:
    """Fill-up tier: open or rule-skipped jobs with fit 70-79, 6+ matched keywords, a software/data/AI title and
    clean eligibility. Strong matches never land here. Best first."""
    rows = conn.execute("SELECT * FROM jobs WHERE status = 'new' OR (status = 'skipped' AND skip_reason LIKE ?)",
                        (AUTO_SKIP + "%",)).fetchall()
    pick = [r for r in _order(rows) if fit_score(r) < MIN_FIT and not problems(r, today, "good")]
    return [r["id"] for r in pick][:limit]


def mark_good(conn: sqlite3.Connection, job_ids: list[int]) -> None:
    """Move chosen fill-up jobs into the good tier (open again, so tailoring can take them)."""
    for jid in job_ids:
        conn.execute("UPDATE jobs SET status = 'new', skip_reason = NULL, match_tier = 'good' WHERE id = ?", (jid,))
    conn.commit()


def sweep(conn: sqlite3.Connection, today: str | None = None) -> int:
    """Skip open jobs that are not strong matches, with the reason (re-judged on every reprocess)."""
    n = 0
    for r in conn.execute("SELECT * FROM jobs WHERE status IN ('new', 'tailored') AND source != 'manual'").fetchall():
        p = problems(r, today)            # judged by its own tier: good-tier jobs keep the 70+ floor
        if p:
            conn.execute("UPDATE jobs SET status = 'skipped', skip_reason = ? WHERE id = ?",
                         (AUTO_SKIP + "; ".join(p), r["id"]))
            n += 1
    conn.commit()
    return n
