"""Daily summary (reports/YYYY-MM-DD.md) and learn queue (reports/learn_queue.md)."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from tailorbird.config import DATA_DIR, REPORTS_DIR
from tailorbird.models import SourceResult
from tailorbird import targets
from tailorbird.pipeline import MIN_KEYWORDS, fit_score, rank_key, ranked, term_group

LEARN_MIN_COUNT = 3
RUNS_DIR = DATA_DIR / "runs"


def save_run(results: list[SourceResult], today: date | None = None, runs_dir: Path = RUNS_DIR) -> Path:
    """Remember per-source counts so the daily report can be regenerated later (python -m tailorbird.reprocess)."""
    today = today or targets.today()
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{today.isoformat()}.json"
    existing = json.loads(path.read_text()) if path.exists() else []
    existing += [{"name": r.name, "seen": r.seen, "already_known": r.already_known,
                  "messages": r.messages, "ok": r.ok} for r in results]
    path.write_text(json.dumps(existing, indent=1))
    return path


def load_runs(today: date | None = None, runs_dir: Path = RUNS_DIR) -> list[SourceResult]:
    """Per-source stats for the day: the latest run of each source, plus a note on earlier runs.

    Every run pages through the same listing, so adding runs up would double-count "Looked at".
    """
    today = today or targets.today()
    path = runs_dir / f"{today.isoformat()}.json"
    runs: dict[str, list[dict]] = {}
    for r in json.loads(path.read_text()) if path.exists() else []:
        runs.setdefault(r["name"], []).append(r)
    out = []
    for name, rs in runs.items():
        last = rs[-1]
        res = SourceResult(name, seen=last["seen"], already_known=last["already_known"],
                           messages=list(last["messages"]), ok=last["ok"])
        earlier = rs[:-1]
        if earlier:
            failed = sum(1 for r in earlier if not r["ok"])
            note = f"Latest of {len(rs)} runs today"
            if failed:
                note += f" ({failed} earlier run{'s' if failed > 1 else ''} failed)"
            res.messages.insert(0, note)
        out.append(res)
    return out


def _cell(text) -> str:
    return str(text if text is not None else "").replace("|", "/").replace("\n", " ").strip()


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:.0f}%"


APPLY_SOON_DAYS = 7


def _term(r) -> str:
    st = json.loads(r["structured_json"] or "{}")
    t = st.get("work_term") or ""
    return "" if "search)" in t else t      # placeholder from the v3 migration: term not known yet


def _apply_soon_ok(r) -> bool:
    flags = json.loads(r["review_flags"] or "[]")
    return (r["keyword_count"] or 0) >= MIN_KEYWORDS and not any(f.startswith("Field unclear") for f in flags)


def _job_table(rows, start: int = 1) -> list[str]:
    out = ["| # | Company | Title | Term | Deadline | Source | Fit | Projected | Can defend | Learning | Keywords | "
           "True gaps | Flags | Link |",
           "|---:|---|---|---|---|---|---:|---:|---:|---:|---:|---|---|---|"]
    for i, r in enumerate(rows, start):
        gaps = ", ".join(json.loads(r["true_gaps"] or "[]")) or "none"
        flags = "; ".join(json.loads(r["review_flags"] or "[]"))
        out.append(f"| {i} | {_cell(r['company'])} | {_cell(r['title'])} | {_cell(_term(r))} | "
                   f"{_cell(r['deadline'])} | {r['source']} | {fit_score(r):.0f} | "
                   f"{_pct(r['match_projected'])} | {_pct(r['match_can_defend'])} | {_pct(r['match_learning'])} | "
                   f"{r['keyword_count'] if r['keyword_count'] is not None else ''} | "
                   f"{_cell(gaps)} | {_cell(flags)} | [open]({r['url']}) |")
    return out


def write_daily(conn: sqlite3.Connection, results: list[SourceResult], new_rows: list[dict],
                reports_dir: Path = REPORTS_DIR, today: date | None = None) -> Path:
    today = today or targets.today()
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{today.isoformat()}.md"

    kept = [r for r in new_rows if r["status"] == "new"]
    title_only = [r for r in new_rows if r["status"] == "skipped" and (r["skip_reason"] or "").startswith("Title only")]
    skipped = [r for r in new_rows if r["status"] == "skipped" and r not in title_only]
    review = [r for r in kept if r.get("eligibility_status") == "review"]

    out = [f"# Tailorbird daily summary: {today.isoformat()}", ""]

    soon_end = (today + timedelta(days=APPLY_SOON_DAYS)).isoformat()
    soon = [r for r in conn.execute(
        "SELECT * FROM jobs WHERE status = 'new' AND deadline IS NOT NULL AND deadline >= ? AND deadline <= ?",
        (today.isoformat(), soon_end)).fetchall() if _apply_soon_ok(r)]
    out += [f"## Apply soon (deadline in the next {APPLY_SOON_DAYS} days)", "",
            f"Only postings with {MIN_KEYWORDS}+ technical keywords and a clear field. "
            "Your first-priority term first, each group sorted by soonest deadline.", ""]
    if not soon:
        out += ["None.", ""]
    labels = targets.term_labels()
    for g, label in enumerate(labels):
        group = sorted((r for r in soon if term_group(r) == g), key=lambda r: (r["deadline"], rank_key(r)))
        if g == len(labels) - 1 and not group:
            continue
        out += [f"### {label}", ""]
        out += _job_table(group) if group else ["None."]
        out.append("")
    out += ["## New jobs by source", "", "| Source | Looked at | Already known | New | Kept | Skipped | Notes |",
            "|---|---:|---:|---:|---:|---:|---|"]
    for res in results:
        mine = [r for r in new_rows if r["source"].startswith(res.name)]
        out.append(f"| {res.name} | {res.seen} | {res.already_known} | {len(mine)} | "
                   f"{sum(r['status'] == 'new' for r in mine)} | {sum(r['status'] == 'skipped' for r in mine)} | "
                   f"{_cell('; '.join(res.messages)) or ('OK' if res.ok else 'FAILED')} |")
    out += ["", f"Total new: {len(new_rows)} (kept {len(kept)}, skipped after reading the posting {len(skipped)}, "
            f"skipped by title only {len(title_only)}, eligibility to review {len(review)})", ""]

    if review:
        out += ["## Kept, but check eligibility", ""]
        for r in review:
            out.append(f"- {_cell(r['company'])}: {_cell(r['title'])}: {_cell(r['eligibility_reason'])} {r['url']}")
        out.append("")

    out += ["## Skipped after reading the posting", ""]
    if skipped:
        for reason, n in Counter(r["skip_reason"] for r in skipped).most_common():
            out.append(f"- **{reason}**: {n}")
        out += ["", "<details><summary>Skipped postings</summary>", ""]
        for r in skipped:
            out.append(f"- {_cell(r['company'])}: {_cell(r['title'])} ({_cell(r['skip_reason'])}) {r['url']}")
        out += ["", "</details>"]
    else:
        out.append("None.")
    out.append("")

    out += ["## Skipped by title only (posting not opened)", "",
            "Clearly non-tech titles.", ""]
    if title_only:
        for r in sorted(title_only, key=lambda r: (r["company"].lower(), r["title"].lower())):
            out.append(f"- {_cell(r['company'])}: {_cell(r['title'])} "
                       f"({_cell(r['skip_reason'].removeprefix('Title only: '))}) {r['url']}")
    else:
        out.append("None.")
    out.append("")

    top = ranked(conn, 25)
    out += ["## Top 25 open jobs", "",
            f"Terms in your priority order ({', '.join(targets.term_labels())}). "
            f"Within each term by fit score: 55% projected match (scaled down below {MIN_KEYWORDS} keywords), "
            "30% keywords matched (capped at 15), "
            "+15 for core titles (software, data, analytics, AI, ML, full stack, backend), "
            "-25 for specialty titles unless the posting names 5+ of your can_defend skills.", ""]
    out += _job_table(top) if top else ["No open jobs yet."]
    out.append("")
    path.write_text("\n".join(out))
    return path


def write_learn_queue(conn: sqlite3.Connection, reports_dir: Path = REPORTS_DIR,
                      min_count: int = LEARN_MIN_COUNT) -> tuple[Path, list[tuple[str, int]]]:
    """True gaps seen in >= min_count open postings, most common first. Regenerated each run."""
    counts: Counter[str] = Counter()
    for (gaps,) in conn.execute("SELECT true_gaps FROM jobs WHERE status != 'skipped' AND true_gaps IS NOT NULL"):
        counts.update(set(json.loads(gaps)))
    top = [(k, n) for k, n in counts.most_common() if n >= min_count]
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / "learn_queue.md"
    lines = ["# Learn queue", "",
             f"True gaps (not in can_defend or learning) that appear in {min_count}+ open postings.",
             "These never go on the resume. Learn them first, then move them into profile/skills.json.",
             f"Updated {targets.today().isoformat()}.", "", "| Keyword | Postings |", "|---|---:|"]
    lines += [f"| {k} | {n} |" for k, n in top] or ["| (none yet) | |"]
    path.write_text("\n".join(lines) + "\n")
    return path, top
