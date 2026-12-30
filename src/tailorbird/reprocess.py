"""Re-check saved jobs with the current filters and profile/skills.json, without fetching anything.

Usage: python -m tailorbird.reprocess
- Open jobs (status 'new') get the target filter again; ones that no longer fit become 'skipped'.
- Every open job gets its keyword match recomputed (use this after editing skills.json).
- Eligibility is re-checked from the description (and any stored source fields).
- Jobs skipped by the target filter that now fit are removed so the next discovery run re-opens them
  and checks eligibility from fresh source data (their eligibility was never checked).
- Automatic skips made by Tailorbird's match rules ("Auto-skip: ...": thresholds, eligibility, keywords)
  are re-opened and judged again with the current rules and skills.json; the ones that still fail are
  skipped again. Your own skips ("Not interested", "Drop") and applied jobs are final.
- Title-only skips and jobs already tailored or further along are not touched.
- Rewrites today's daily report and the learn queue.
"""

from __future__ import annotations

import json
import re
import sys

from tailorbird.config import setup_logging
from tailorbird.db import backup_db, init_db
from tailorbird.filters import check_eligibility, check_structured, check_target
from tailorbird.keywords import KeywordMatcher
from tailorbird.pipeline import apply_match, combine_eligibility
from tailorbird.report import load_runs, write_daily, write_learn_queue


# Only skips made by check_target are re-checked; any other skip reason is left alone.
_TARGET_REASON = re.compile(r"Not an internship|Not software|General IT|Out-of-scope field|Wrong term")


def reopen_auto_skips(conn) -> int:
    """Re-open rule-based auto-skips: back to 'tailored' if a tailored resume exists, else 'new'."""
    rows = conn.execute("SELECT j.id, a.resume_path, a.status AS app_status FROM jobs j LEFT JOIN applications a "
                        "ON a.job_id = j.id WHERE j.status = 'skipped' AND j.skip_reason LIKE 'Auto-skip: %'").fetchall()
    for r in rows:
        back = "tailored" if r["resume_path"] and r["app_status"] == "tailored" else "new"
        conn.execute("UPDATE jobs SET status = ?, skip_reason = NULL WHERE id = ?", (back, r["id"]))
    conn.commit()
    return len(rows)


def reprocess(conn, matcher: KeywordMatcher) -> dict:
    stats = {"checked": 0, "now_skipped": 0, "rescored": 0, "requeued": 0}
    stats["auto_reopened"] = reopen_auto_skips(conn)
    for r in conn.execute("SELECT * FROM jobs WHERE status = 'skipped' AND eligibility_status IS NULL "
                          "AND skip_reason NOT LIKE 'Title only%'").fetchall():
        if not _TARGET_REASON.match(r["skip_reason"] or ""):
            continue      # skipped by a source (outside the US, clearance) or by you
        st = json.loads(r["structured_json"] or "{}")
        if check_target(r["title"], r["description"], term=st.get("work_term"), job_type=st.get("job_type")).keep:
            conn.execute("DELETE FROM jobs WHERE id = ?", (r["id"],))
            stats["requeued"] += 1
    rows = conn.execute("SELECT * FROM jobs WHERE status = 'new'").fetchall()
    for r in rows:
        stats["checked"] += 1
        st = json.loads(r["structured_json"] or "{}")
        target = check_target(r["title"], r["description"], term=st.get("work_term"), job_type=st.get("job_type"))
        if not target.keep:
            conn.execute("UPDATE jobs SET status='skipped', skip_reason=? WHERE id=?", (target.skip_reason, r["id"]))
            stats["now_skipped"] += 1
            continue
        text = check_eligibility(r["title"], r["description"], r["company"])
        struct = check_structured({k: v for k, v in st.items() if k in
                                   ("visa_sponsorship", "opt_cpt", "work_authorization", "graduation_date")} or None)
        elig = combine_eligibility(text, struct)
        if not elig.keep:
            conn.execute("UPDATE jobs SET status='skipped', skip_reason=?, eligibility_status=?, eligibility_reason=? "
                         "WHERE id=?", (elig.skip_reason, elig.eligibility_status, elig.eligibility_reason, r["id"]))
            stats["now_skipped"] += 1
            continue
        conn.execute("UPDATE jobs SET eligibility_status=?, eligibility_reason=? WHERE id=?",
                     (elig.eligibility_status, elig.eligibility_reason, r["id"]))
        flags = list(target.flags) + list(elig.flags)
        if elig.eligibility_status == "review":
            flags.append(f"Eligibility: {elig.eligibility_reason}")
        row = {}
        apply_match(row, matcher.match(f"{r['title']}\n{r['description'] or ''}"), flags,
                    has_description=bool((r["description"] or "").strip()))
        if r["easy_apply"]:
            flags.append("LinkedIn Easy Apply only")
        conn.execute(
            "UPDATE jobs SET match_can_defend=?, match_learning=?, match_projected=?, true_gaps=?, "
            "keyword_count=?, review_flags=? WHERE id=?",
            (row["match_can_defend"], row["match_learning"], row["match_projected"], row["true_gaps"],
             row["keyword_count"], json.dumps(list(dict.fromkeys(flags))) if flags else None, r["id"]))
        stats["rescored"] += 1
    # Tailored jobs keep their status and eligibility; only the keyword match follows the current skills.json.
    for r in conn.execute("SELECT * FROM jobs WHERE status = 'tailored'").fetchall():
        flags = json.loads(r["review_flags"] or "[]")
        row = {}
        apply_match(row, matcher.match(f"{r['title']}\n{r['description'] or ''}"), [],
                    has_description=bool((r["description"] or "").strip()))
        conn.execute("UPDATE jobs SET match_can_defend=?, match_learning=?, match_projected=?, true_gaps=?, "
                     "keyword_count=? WHERE id=?",
                     (row["match_can_defend"], row["match_learning"], row["match_projected"], row["true_gaps"],
                      row["keyword_count"], r["id"]))
        stats["tailored_rescored"] = stats.get("tailored_rescored", 0) + 1
    conn.commit()
    from tailorbird.matches import sweep             # strong matches only; re-judged on every reprocess
    stats["auto_skipped"] = sweep(conn)
    from tailorbird.dedupe import hide_duplicates     # same role on another board, or already applied to
    stats["duplicates_hidden"] = len(hide_duplicates(conn))
    return stats


def main() -> int:
    setup_logging()
    backup_db("reprocess")
    conn = init_db()
    stats = reprocess(conn, KeywordMatcher())
    print(f"Re-judged {stats['auto_reopened']} auto-skips; {stats['auto_skipped']} jobs are "
          f"auto-skipped under the current rules.")
    print(f"Rescored {stats.get('tailored_rescored', 0)} tailored jobs' match. Checked {stats['checked']} open jobs: {stats['now_skipped']} no longer fit, "
          f"{stats['rescored']} rescored; {stats['requeued']} earlier skips now fit and will be re-opened next run.")
    today_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM jobs WHERE date(created_at, 'localtime') = date('now', 'localtime')")]
    print(f"Report: {write_daily(conn, load_runs(), today_rows)}")
    path, top = write_learn_queue(conn)
    print(f"Learn queue: {path} ({len(top)} keywords)")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
