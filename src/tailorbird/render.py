"""Fill in missing descriptions by rendering the posting page in a headless browser, then re-run the filters.

Usage: python -m tailorbird.render [--limit 100]

Read-only: each page is loaded and its text read; nothing is clicked, typed or submitted. The browser is a
fresh one with no saved cookies or profile , so no login is ever sent to these
sites. LinkedIn links and shorteners are never opened.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import time

from tailorbird.config import setup_logging
from tailorbird.db import backup_db, init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.models import Known, RawJob
from tailorbird.pipeline import process
from tailorbird.sources import web

log = logging.getLogger("tailorbird.render")

SOURCES = ("simplify", "hiringcafe", "boards")
MIN_TEXT = 400            # shorter than this is a loading screen or an error page, not a posting
PAGE_TIMEOUT_MS = 30000
_JUNK_LINE = re.compile(r"^(?:apply(?: now| for this job)?|share|save|sign in|log in|menu|search|cookie\w*.*|"
                        r"accept(?: all)?(?: cookies)?|back to (?:jobs|search)|×|skip to .*)$", re.I)


def missing(conn, limit: int | None = None):
    rows = conn.execute(f"SELECT * FROM jobs WHERE source IN ({','.join('?' * len(SOURCES))}) AND status = 'new' "
                        "AND (description IS NULL OR description = '') ORDER BY id", SOURCES).fetchall()
    return rows[:limit] if limit else rows


def clean_text(text: str) -> str:
    lines = [l.strip() for l in (text or "").splitlines()]
    lines = [l for l in lines if l and not _JUNK_LINE.match(l)]
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def page_text(page, url: str) -> str:
    """Rendered posting text: the JobPosting JSON-LD if the rendered page has one, else the main/body text."""
    page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    for block in page.locator("script[type='application/ld+json']").all_text_contents():
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                from tailorbird.sources.web import html_to_text
                return html_to_text(item["description"])
    for sel in ("main", "[role=main]", "article", "body"):
        loc = page.locator(sel)
        if loc.count():
            text = clean_text(loc.first.inner_text(timeout=5000))
            if len(text) >= MIN_TEXT:
                return text
    return ""


def reclassify(conn, row, description: str, how: str, matcher: KeywordMatcher) -> dict:
    """Store the description and run the normal target / eligibility / keyword pipeline again."""
    st = json.loads(row["structured_json"] or "{}")
    st["description_from"] = how
    job = RawJob(source=row["source"], company=row["company"], title=row["title"], url=row["url"],
                 external_id=row["external_id"], ats=row["ats"], location=row["location"],
                 posted_date=row["posted_date"], deadline=row["deadline"],
                 application_method=row["application_method"], easy_apply=bool(row["easy_apply"]),
                 description=description, structured=st)
    conn.execute("DELETE FROM jobs WHERE id = ?", (row["id"],))
    new = process(conn, job, matcher, Known())    # same posting, so no duplicate check against itself
    conn.commit()
    return new


def run(limit: int | None = None, conn=None, render=None) -> dict:
    own = conn is None
    if own:
        backup_db("render")
        conn = init_db()
    rows = missing(conn, limit)
    stats = {"rendered": 0, "still_empty": 0, "kept": 0, "skipped": 0, "blocked": 0}
    if not rows:
        return stats
    matcher = KeywordMatcher()
    browser = pw = None
    if render is None:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(accept_downloads=False)   # fresh: no cookies, no profile
        page = ctx.new_page()
        render = lambda url: page_text(page, url)
    try:
        for r in rows:
            if not web.allowed_url(r["url"]) or (pw and not web.robots_allowed(r["url"])):
                stats["blocked"] += 1
                continue
            try:
                text = render(r["url"])
            except Exception as e:
                log.info("render failed for %s: %s", r["url"], e)
                text = ""
            if len(text) < MIN_TEXT:
                stats["still_empty"] += 1
            else:
                stats["rendered"] += 1
                new = reclassify(conn, r, text, "rendered page", matcher)
                stats["kept" if new and new["status"] == "new" else "skipped"] += 1
                log.info("%s | %s -> %s %s", r["company"], r["title"], new["status"] if new else "?",
                         (new or {}).get("skip_reason") or "")
            if pw:
                time.sleep(random.uniform(2, 4))
    finally:
        if browser:
            browser.close()
            pw.stop()
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render pages for jobs with no description, then re-filter them.")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)
    setup_logging()
    s = run(args.limit)
    print(f"Rendered {s['rendered']} pages: {s['kept']} still open, {s['skipped']} now skipped by the filters. "
          f"{s['still_empty']} pages had no readable posting; {s['blocked']} links not opened.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
