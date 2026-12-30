"""Record what you did with a role.

    python -m tailorbird.applications applied <job_id> [<job_id> ...] --note "applied on the company site"
    python -m tailorbird.applications skip <job_id> [...] --note "weak fit"
    python -m tailorbird.applications retailor <job_id> [...]

Tailorbird never applies anywhere. "Applied" only records that you applied yourself, so the role leaves
New matches and is never tailored again. This module never contacts an employer or a job site.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime

from tailorbird.db import init_db
from tailorbird import targets

DONE_STATUSES = ("applied",)                  # tailoring must never touch these
RETAILOR_FLAG = "Needs a fresh tailor (built under older rules)"


def _job_status(conn: sqlite3.Connection, job_id: int) -> str:
    row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise ValueError(f"No job with id {job_id}")
    return row[0]


def mark_skipped(conn: sqlite3.Connection, job_id: int, note: str) -> None:
    """You decided not to apply. The job leaves every queue; its resume files stay on disk."""
    if _job_status(conn, job_id) in DONE_STATUSES:
        raise ValueError(f"Job {job_id} is already marked as applied; not skipping it")
    conn.execute("UPDATE jobs SET status = 'skipped', skip_reason = ?, skipped_at = ? WHERE id = ?",
                 (f"Owner: {note}", targets.now().isoformat(timespec="seconds"), job_id))
    conn.commit()


def mark_retailor(conn: sqlite3.Connection, job_id: int) -> None:
    """Reopen a tailored job so the next tailoring run rebuilds it from scratch."""
    status = _job_status(conn, job_id)
    if status not in ("tailored", "new"):
        raise ValueError(f"Job {job_id} is {status}; only tailored jobs can be re-tailored")
    row = conn.execute("SELECT review_flags FROM jobs WHERE id = ?", (job_id,)).fetchone()
    flags = json.loads(row[0] or "[]")
    if RETAILOR_FLAG not in flags:
        flags.append(RETAILOR_FLAG)
    conn.execute("UPDATE jobs SET status = 'new', review_flags = ? WHERE id = ?", (json.dumps(flags), job_id))
    conn.commit()


def needs_retailor(row) -> bool:
    return RETAILOR_FLAG in json.loads(row["review_flags"] or "[]")


def mark_applied(conn: sqlite3.Connection, job_id: int, note: str) -> None:
    """You applied yourself (on the employer's site). Records the time; nothing is sent anywhere."""
    job = conn.execute("SELECT id, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not job:
        raise ValueError(f"No job with id {job_id}")
    if job[1] == "skipped":
        raise ValueError(f"Job {job_id} was skipped; not marking it applied")
    now = targets.now().isoformat(timespec="seconds")
    row = conn.execute("SELECT notes FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    notes = {}
    if row and row[0]:
        try:
            notes = json.loads(row[0])
        except json.JSONDecodeError:
            notes = {"previous_notes": row[0]}
    notes["owner_note"] = note
    if row:
        conn.execute("UPDATE applications SET status = 'applied', applied_at = ?, notes = ? WHERE job_id = ?",
                     (now, json.dumps(notes), job_id))
    else:
        conn.execute("INSERT INTO applications (job_id, status, applied_at, notes) VALUES (?, 'applied', ?, ?)",
                     (job_id, now, json.dumps(notes)))
    conn.execute("UPDATE jobs SET status = 'applied' WHERE id = ?", (job_id,))
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tailorbird.applications", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("applied", help="mark roles you applied to yourself")
    s.add_argument("job_ids", type=int, nargs="+")
    s.add_argument("--note", default="applied")
    k = sub.add_parser("skip", help="take roles out of every queue (you decided not to apply)")
    k.add_argument("job_ids", type=int, nargs="+")
    k.add_argument("--note", required=True)
    r = sub.add_parser("retailor", help="queue tailored roles for a fresh tailor in the next run")
    r.add_argument("job_ids", type=int, nargs="+")
    args = ap.parse_args(argv)
    conn = init_db()
    for job_id in args.job_ids:
        try:
            if args.cmd == "applied":
                mark_applied(conn, job_id, args.note)
                print(f"Job {job_id}: applied ({args.note})")
            elif args.cmd == "skip":
                mark_skipped(conn, job_id, args.note)
                print(f"Job {job_id}: skipped ({args.note})")
            else:
                mark_retailor(conn, job_id)
                print(f"Job {job_id}: queued for a fresh tailor")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
