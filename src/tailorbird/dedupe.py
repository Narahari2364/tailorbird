"""Cross-source duplicates: the same role posted on two boards, or a role you have already applied to.

Two jobs are the same role when their employers are related (same name after normalizing, one name inside the
other, a name in parentheses, or a group in config/related_employers.json) and their titles have the same
words once term words ("Spring 2027"), role-type words ("Co-op", "Intern"), filler words and punctuation are
removed (in any order). Open duplicates are hidden (status 'skipped', reason starting with "Duplicate:"),
keeping the copy that already has a resume (else the oldest); an open role matching an applied job is
hidden too.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path

from tailorbird.config import PROJECT_ROOT

log = logging.getLogger(__name__)

RELATED_PATH = PROJECT_ROOT / "config" / "related_employers.json"
DUPLICATE = "Duplicate: "
_SUFFIX = re.compile(r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|plc|gmbh|the|"
                     r"holdings?|group)\b\.?", re.I)
_TERM = re.compile(r"\b(spring|summer|fall|winter|autumn)\b|\b20\d\d\b|\b(co[\s-]?op|coop|intern(ship)?s?|"
                   r"student|undergrad(uate)?|program|position|role|remote|hybrid|on[\s-]?site)\b", re.I)


def _clean(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower().replace("&", " and "))
    return re.sub(r"\s+", " ", s).strip()


def company_names(name: str) -> set[str]:
    """Normalized forms of an employer name: the whole name, the part before and inside parentheses,
    and the part before a comma ("Example University, Office of the Provost")."""
    parts = {name}
    m = re.match(r"\s*(.*?)\s*\((.*?)\)\s*$", name or "")
    if m:
        parts |= {m.group(1), m.group(2)}
    if "," in (name or ""):
        parts.add(name.split(",")[0])
    out = set()
    for p in parts:
        c = _clean(_SUFFIX.sub(" ", p))
        if c:
            out.add(c)
    return out


def load_groups(path: Path = RELATED_PATH) -> list[set[str]]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    return [set().union(*(company_names(n) for n in g)) for g in data.get("groups", [])]


def related_employers(a: str, b: str, groups: list[set[str]]) -> bool:
    na, nb = company_names(a), company_names(b)
    if na & nb:
        return True
    for x in na:
        for y in nb:
            short, long = sorted((x, y), key=len)
            if len(short) >= 5 and re.search(rf"\b{re.escape(short)}\b", long):
                return True
    return any(na & g and nb & g for g in groups)


def title_words(title: str) -> list[str]:
    return _clean(_TERM.sub(" ", _clean(title))).split()


_STOP = {"and", "of", "the", "for", "in", "a", "an", "to", "with"}


def same_title(a: str, b: str) -> bool:
    """The same words once term, role-type and filler words are gone (order doesn't matter). An extra word
    changes the role ("Business Analytics" vs "Business Intelligence"), so it is not a match."""
    sa = {w for w in title_words(a) if w not in _STOP}
    sb = {w for w in title_words(b) if w not in _STOP}
    return len(sa) >= 2 and sa == sb


def same_role(a, b, groups: list[set[str]]) -> bool:
    return same_title(a["title"], b["title"]) and related_employers(a["company"], b["company"], groups)


def _hide(conn, job_id: int, reason: str) -> None:
    conn.execute("UPDATE jobs SET status = 'skipped', skip_reason = ? WHERE id = ? AND status IN ('new', 'tailored')",
                 (DUPLICATE + reason, job_id))
    log.info("DUPLICATE job=%s: %s", job_id, reason)


def hide_duplicates(conn: sqlite3.Connection, groups: list[set[str]] | None = None) -> list[tuple[int, str]]:
    """Hide open roles that duplicate an applied job, or another open copy. Returns
    [(job_id, reason)]."""
    groups = load_groups() if groups is None else groups
    applied = conn.execute("SELECT id, source, company, title FROM jobs WHERE status = 'applied'").fetchall()
    open_ = conn.execute("SELECT j.id, j.source, j.company, j.title, a.resume_path FROM jobs j LEFT JOIN "
                         "applications a ON a.job_id = j.id WHERE j.status IN ('new', 'tailored')").fetchall()
    hidden: list[tuple[int, str]] = []
    gone: set[int] = set()
    for r in open_:
        hit = next((x for x in applied if same_role(r, x, groups)), None)
        if hit:
            why = f"you already applied to this role ({hit['company']}: {hit['title']}, job {hit['id']})"
            _hide(conn, r["id"], why)
            hidden.append((r["id"], why))
            gone.add(r["id"])
    # keep order: a copy that already has a resume, then the oldest
    keep_order = sorted([r for r in open_ if r["id"] not in gone], key=lambda r: (r["resume_path"] is None, r["id"]))
    kept: list = []
    for r in keep_order:
        twin = next((k for k in kept if same_role(r, k, groups)), None)
        if twin is None:
            kept.append(r)
            continue
        why = f"same role as {twin['company']}: {twin['title']} on {twin['source']} (job {twin['id']})"
        _hide(conn, r["id"], why)
        hidden.append((r["id"], why))
    conn.commit()
    return hidden
