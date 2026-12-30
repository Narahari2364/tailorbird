"""Discovery run.  Usage: python -m tailorbird.discover [--sources simplify,hiringcafe,boards] [--limit 150]

Sources are public and read-only (config/sources.json). Each new posting goes through the target filter,
the eligibility filter and the keyword match, then lands in the database."""

from __future__ import annotations

import argparse
import importlib
import logging
import sys

from tailorbird import targets
from tailorbird.config import setup_logging
from tailorbird.db import backup_db, init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.models import SourceError, SourceResult
from tailorbird.pipeline import apply_updates, load_known, process
from tailorbird.report import load_runs, save_run, write_daily, write_learn_queue

log = logging.getLogger("tailorbird.discover")

# name -> module exposing fetch(known, limit) -> SourceResult
RENDER_LIMIT = targets.sources()["render_per_run"]   # pages rendered per run for postings with no description

SOURCES = {
    "simplify": "tailorbird.sources.simplify",
    "hiringcafe": "tailorbird.sources.hiringcafe",
    "boards": "tailorbird.sources.boards",
}


def run(source_names: list[str], limit: int | dict, full_scan: bool = False, backup: bool = True) -> int:
    """limit: new postings per source, or {source: limit}."""
    if backup:
        backup_db("daily-run")
    conn = init_db()
    matcher = KeywordMatcher()
    results: list[SourceResult] = []
    new_rows: list[dict] = []

    for name in source_names:
        known = load_known(conn)
        res_holder: dict = {}

        def emit(job, name=name):
            row = process(conn, job, matcher, known)
            counts = res_holder.setdefault("counts", {"new": 0, "dup": 0})
            if row is None:
                counts["dup"] += 1
            else:
                counts["new"] += 1
                new_rows.append(row)

        try:
            mod = importlib.import_module(SOURCES[name])
            n = limit.get(name, 150) if isinstance(limit, dict) else limit
            res = mod.fetch(known, n, full_scan=full_scan, emit=emit,
                            update=lambda key, fields: apply_updates(conn, {key: fields}))
        except SourceError as e:
            log.warning("%s: %s", name, e)
            res = SourceResult(name, ok=False, messages=[str(e)])
        except Exception as e:  # one broken source must not stop the others
            log.exception("%s failed", name)
            res = SourceResult(name, ok=False, messages=[f"Error: {e}"])
        res.already_known += res_holder.get("counts", {}).get("dup", 0)
        if not res.seen:   # source stopped early: count what was stored
            res.seen = res_holder.get("counts", {}).get("new", 0)
        results.append(res)
        if res.updates:
            log.info("%s: filled in details on %d known jobs", name, apply_updates(conn, res.updates))
        for job in res.jobs:   # sources that return jobs instead of emitting them
            emit(job)
        log.info("%s: looked at %d, new %d", name, res.seen, res_holder.get("counts", {}).get("new", 0))

    if any(n in ("simplify", "hiringcafe", "boards") for n in source_names):
        try:   # pages that need JavaScript: render them (read-only, fresh browser) and re-filter
            from tailorbird import render
            st = render.run(limit=RENDER_LIMIT, conn=conn)
            log.info("render: %d pages read, %d still open, %d skipped, %d without a readable posting",
                     st["rendered"], st["kept"], st["skipped"], st["still_empty"])
        except Exception:
            log.exception("render step failed")
    save_run(results)
    today_rows = [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE date(created_at, 'localtime') = date('now', 'localtime')")]
    report = write_daily(conn, load_runs(), today_rows)
    lq, top = write_learn_queue(conn)
    print(f"Report: {report}")
    print(f"Learn queue: {lq} ({len(top)} keywords)")
    conn.close()
    return 0 if all(r.ok for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Find new internships, filter, match, and report.")
    ap.add_argument("--sources", default=",".join(targets.sources()["enabled"]),
                    help=f"comma list from: {', '.join(SOURCES)} (default: config/sources.json)")
    ap.add_argument("--limit", type=int, default=targets.sources()["per_run_limit"],
                    help="max new postings per source")
    ap.add_argument("--full-scan", action="store_true",
                    help="page through every search result instead of stopping at the first fully known page")
    args = ap.parse_args(argv)
    setup_logging()
    names = [s.strip() for s in args.sources.split(",") if s.strip()]
    unknown = [s for s in names if s not in SOURCES]
    if unknown:
        ap.error(f"unknown source(s): {', '.join(unknown)}")
    return run(names, args.limit, args.full_scan)


if __name__ == "__main__":
    sys.exit(main())
