"""Tailorbird review app: a small password-protected web app for your new matches, made for a phone.

Usage: python -m tailorbird.review_app            (then open the printed http://<your-computer>:8765 on the phone)
       python -m tailorbird.review_app --demo     (the sample data in demo/, no setup needed)

Runs on your computer and listens on the local network. The password and the cookie-signing secret come
from .env (TAILORBIRD_REVIEW_PASSWORD, TAILORBIRD_REVIEW_SECRET); the app refuses to start without them.
Tailorbird never applies or submits anything: the app lists new matches with their tailored resumes, you
apply yourself on the employer's site, then tap "Mark as applied" (or "Not interested", or "Drop" when the
posting is closed).
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from tailorbird import applications as apps
from tailorbird import targets
from tailorbird.config import PROJECT_ROOT
from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.models import Known, RawJob
from tailorbird.pipeline import fit_score, process, rank_key, term_group
from tailorbird.sources import web

PORT = 8765
COOKIE = "tb_session"
SESSION_DAYS = 30
FILE_ROOTS = ("resumes", "data/tailor", "data/demo/resumes")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_cfg: dict = {}


# ------------------------------------------------------------------ config & auth ----

def load_config(env_path: Path | None = None, demo: bool = False) -> dict:
    from dotenv import dotenv_values
    vals = {**dotenv_values(env_path or PROJECT_ROOT / ".env"), **{k: v for k, v in os.environ.items()
                                                                  if k.startswith("TAILORBIRD_REVIEW_")}}
    pw, secret = vals.get("TAILORBIRD_REVIEW_PASSWORD"), vals.get("TAILORBIRD_REVIEW_SECRET")
    if demo and not pw:
        pw, secret = "demo-password", "demo-secret-not-for-real-use"     # demo data only, on this computer
    if not pw or not secret or len(pw) < 12:
        raise SystemExit("Set TAILORBIRD_REVIEW_PASSWORD (12+ characters) and TAILORBIRD_REVIEW_SECRET in .env")
    return {"password": pw, "secret": secret.encode()}


def _sign(ts: str) -> str:
    return hmac.new(_cfg["secret"], ts.encode(), hashlib.sha256).hexdigest()


def session_ok(cookie: str | None) -> bool:
    if not cookie or "." not in cookie:
        return False
    ts, sig = cookie.split(".", 1)
    if not ts.isdigit() or time.time() - int(ts) > SESSION_DAYS * 86400:
        return False
    return hmac.compare_digest(sig, _sign(ts))


@app.middleware("http")
async def require_login(request: Request, call_next):
    if request.url.path in ("/login",) or session_ok(request.cookies.get(COOKIE)):
        return await call_next(request)
    return RedirectResponse("/login", status_code=303)


def conn():
    return init_db(_cfg.get("db_path") or PROJECT_ROOT / "data" / "tailorbird.db")


# --------------------------------------------------------------------- html ----

CSS = """
body{font-family:-apple-system,system-ui,sans-serif;margin:0;background:#f4f4f6;color:#1d1d1f;font-size:16px}
header{background:#2f5d50;color:#fff;padding:12px 16px;display:flex;justify-content:space-between;align-items:center}
header a{color:#fff;text-decoration:none;font-weight:600}
main{padding:12px;max-width:760px;margin:auto}
h2{font-size:18px;margin:20px 4px 8px}
.card{background:#fff;border-radius:12px;padding:14px;margin:8px 0;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.card a.title{font-weight:600;color:#1d1d1f;text-decoration:none;display:block}
.meta{color:#6e6e73;font-size:14px;margin-top:4px}
.pill{display:inline-block;background:#eef;border-radius:10px;padding:2px 8px;font-size:13px;margin:2px 4px 2px 0}
.warn{background:#fff4e5}.bad{background:#fde8e8}.ok{background:#e7f6ec}
.btns{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
button,.btn{font-size:16px;padding:10px 14px;border-radius:10px;border:0;background:#0071e3;color:#fff;text-decoration:none}
button.secondary,.btn.secondary{background:#e5e5ea;color:#1d1d1f}
button.danger{background:#b3261e}
table.hist{width:100%;border-collapse:collapse}table.hist td,table.hist th{padding:4px 6px;
border-bottom:1px solid #eee;text-align:left}h3{font-size:15px;margin:14px 0 6px;color:#444}
h4{font-size:13px;margin:10px 0 4px;color:#666;text-transform:uppercase;letter-spacing:.04em}
.pill.src{background:#eef3fb;color:#29487d;margin:0 6px 4px 0;float:right}
.today{background:#eef7ee;font-size:1.05em}
.pill.good{background:#fff4e0;color:#7a4b00;margin:0 6px 4px 0}
.jobno{font-size:.8em;color:#555;white-space:nowrap;margin-left:4px}
input,textarea,select{width:100%;box-sizing:border-box;font-size:16px;padding:10px;border:1px solid #ccc;border-radius:8px}
label{display:block;font-size:14px;color:#3a3a3c;margin:10px 0 4px}
.empty{color:#6e6e73;padding:4px 8px}
.flash{background:#e7f6ec;border-radius:10px;padding:10px;margin:8px 0}
"""


def e(v) -> str:
    return html.escape("" if v is None else str(v))


def page(title: str, body: str, flash: str | None = None) -> HTMLResponse:
    fl = f'<div class="flash">{e(flash)}</div>' if flash else ""
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>
<style>{CSS}</style></head><body><header><a href="/">Tailorbird</a><a href="/add">+ Add a job</a><a href="/history">History</a></header>
<main>{fl}{body}</main></body></html>""")


def file_url(path: str | None) -> str | None:
    if not path:
        return None
    try:
        rel = Path(path).resolve().relative_to(PROJECT_ROOT.resolve())
    except ValueError:
        return None
    return "/file?p=" + quote(str(rel))


def _term(row) -> str:
    labels = targets.term_labels()
    return labels[min(term_group(row), len(labels) - 1)]


def _gaps(row) -> list[str]:
    return json.loads(row["true_gaps"] or "[]")


def _flags(row) -> list[str]:
    return json.loads(row["review_flags"] or "[]")


def _notes(row) -> dict:
    try:
        return json.loads(row["notes"] or "{}") if row["notes"] else {}
    except (json.JSONDecodeError, IndexError, KeyError):
        return {}


def summary_card(r, extra: str = "") -> str:
    match = f"{r['match_projected']:.0f}%" if r["match_projected"] is not None else "n/a"
    gaps = ", ".join(_gaps(r)[:4]) or "none"
    dl = f" · due {e(r['deadline'])}" if r["deadline"] else ""
    return (f'<div class="card"><a class="title" href="/job/{r["id"]}">{e(r["company"])}: {e(r["title"])}</a>'
            f'<div class="meta">{e(_term(r))}{dl} · match {match} · gaps: {e(gaps)}</div>{extra}</div>')


# ------------------------------------------------------------------ queries ----

LOCAL_TZ = ZoneInfo(targets.load()["timezone"])


def local_dt(value: str | None, utc: bool = False) -> datetime | None:
    """A stored timestamp in your time zone (config/targets.json). jobs.created_at is SQLite's UTC
    'YYYY-MM-DD HH:MM:SS' (utc=True); Tailorbird's own timestamps (applied_at, tailored_at, skipped_at) are
    this computer's local time."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace(" ", "T").replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC") if utc else LOCAL_TZ)
    return dt.astimezone(LOCAL_TZ)


def local_day(value: str | None, utc: bool = False) -> date | None:
    dt = local_dt(value, utc)
    return dt.date() if dt else None


def today_local() -> date:
    return datetime.now(LOCAL_TZ).date()


def day_label(d: date | None) -> str:
    return d.strftime("%A, %b ") + str(d.day) + d.strftime(", %Y") if d else "Date not recorded"


def added_day(r) -> date | None:
    """The day a role was added to New matches: the day its tailored resume was first made (a later rebuild
    keeps that date). Rows from before tailored_at was recorded fall back to the day the job was found."""
    return local_day(_notes(r).get("tailored_at")) or local_day(r["created_at"], utc=True)


def posted_label(r) -> str:
    """'Posted Dec 18', from the posting's own date, if known."""
    raw = (r["posted_date"] or "").strip() if "posted_date" in r.keys() else ""
    try:
        d = date.fromisoformat(raw[:10])
    except ValueError:
        return ""
    return f"Posted {d.strftime('%b')} {d.day}" + ("" if d.year == today_local().year else f", {d.year}")


def posted_html(r) -> str:
    p = posted_label(r)
    return f'<div class="meta">{e(p)}</div>' if p else ""


def group_by_day(rows, day_of) -> list[tuple]:
    """[(day, [rows])], newest day first; rows keep their order within a day; undated rows last."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(day_of(r), []).append(r)
    return sorted(groups.items(), key=lambda kv: (kv[0] is not None, kv[0] or date.min), reverse=True)


def applied_counts(rows, today: date | None = None) -> dict:
    today = today or today_local()
    days = [local_day(r["applied_at"]) for r in rows]
    monday = today - timedelta(days=today.weekday())
    return {"today": sum(d == today for d in days), "week": sum(d is not None and monday <= d <= today for d in days),
            "total": len(rows)}


def history(c, days: int = 30, today: date | None = None) -> list[dict]:
    """Per day (your time zone): new roles (added to New matches that day, i.e. their tailored resume was first made),
    roles marked applied, and roles marked not interested."""
    today = today or today_local()
    out = {today - timedelta(days=i): {"found": 0, "applied": 0, "not_interested": 0, "dropped": 0} for i in range(days)}
    for r in c.execute("SELECT j.created_at, a.notes FROM jobs j JOIN applications a ON a.job_id = j.id "
                       "WHERE a.resume_path IS NOT NULL"):
        d = added_day(r)
        if d in out:
            out[d]["found"] += 1
    for (sub,) in c.execute("SELECT applied_at FROM applications WHERE status = 'applied'"):
        d = local_day(sub)
        if d in out:
            out[d]["applied"] += 1
    for (sk,) in c.execute("SELECT skipped_at FROM jobs WHERE skip_reason LIKE 'Owner: not interested%'"):
        d = local_day(sk)
        if d in out:
            out[d]["not_interested"] += 1
    for (sk,) in c.execute("SELECT skipped_at FROM jobs WHERE skip_reason LIKE 'Owner: dropped%'"):
        d = local_day(sk)
        if d in out:
            out[d]["dropped"] += 1
    return [{"day": d, **v} for d, v in sorted(out.items(), reverse=True)]


def sections(c) -> dict:
    rows = c.execute("SELECT j.*, a.status AS app_status, a.notes, a.resume_path, a.applied_at FROM jobs j "
                     "JOIN applications a ON a.job_id = j.id").fetchall()
    new, applied = [], []
    for r in rows:
        if r["status"] == "applied" or r["app_status"] == "applied":
            applied.append(r)
        elif r["status"] == "tailored" and r["resume_path"]:
            new.append(r)
    new.sort(key=lambda r: (_notes(r).get("tailored_at") or "", r["id"]), reverse=True)     # newest first
    applied.sort(key=lambda r: r["applied_at"] or "", reverse=True)
    good = [r for r in new if r["match_tier"] == "good"]
    strong = [r for r in new if r["match_tier"] != "good"]
    return {"new": strong, "good": good, "applied": applied, "attention": attention(c)}


def today_ready(c) -> tuple[int, int]:
    """(roles tailored today that are ready or applied, the daily target)."""
    from tailorbird.daily import ready_today
    from tailorbird.matches import DAILY_TAILOR
    return ready_today(c, today_local().isoformat()), DAILY_TAILOR


def attention(c) -> list[str]:
    items = []
    try:
        from tailorbird.report import load_runs
        for res in load_runs():
            if not res.ok or any("login needed" in m.lower() for m in res.messages):
                items.append(f"{res.name}: " + "; ".join(res.messages[-2:]))
    except Exception as ex:   # a broken run file must not break the home page
        items.append(f"Could not read today's discovery runs: {ex}")
    for f in sorted((PROJECT_ROOT / "data" / "tailor").glob("*/flagged.json")):
        try:
            d = json.loads(f.read_text())
        except ValueError:
            continue
        jid = f.parent.name
        row = c.execute("SELECT company, title, status FROM jobs WHERE id = ?", (jid,)).fetchone()
        if row and row["status"] == "new":
            items.append(f"Tailoring flagged for {row['company']}: {row['title']} ({d.get('reason', 'honesty check')})")
    return items


# ------------------------------------------------------------------ pages ----

@app.get("/login", response_class=HTMLResponse)
def login_form(msg: str = ""):
    return page("Log in", f"""<div class="card"><form method="post" action="/login">
<label>Password</label><input type="password" name="password" autocomplete="current-password" autofocus>
<div class="btns"><button>Log in</button></div>{'<p class="meta">' + e(msg) + '</p>' if msg else ''}</form></div>""")


@app.post("/login")
def login(password: str = Form("")):
    if not hmac.compare_digest(password.encode(), _cfg["password"].encode()):
        time.sleep(1.5)                       # slow down guessing
        return RedirectResponse("/login?msg=Wrong+password", status_code=303)
    ts = str(int(time.time()))
    r = RedirectResponse("/", status_code=303)
    r.set_cookie(COOKIE, f"{ts}.{_sign(ts)}", max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict")
    return r


def match_card(r, full: bool = False) -> str:
    """One new match: everything needed to decide and apply, plus the two buttons."""
    from tailorbird.matches import eligibility_notes
    match = f"{r['match_projected']:.0f}%" if r["match_projected"] is not None else "n/a"
    pdf = file_url(r["resume_path"])
    notes = eligibility_notes(r)
    title = (f'<span class="pill src">{e(source_label(r))}</span><b>{e(r["company"])}</b><div>{e(r["title"])}</div>'
             if full else
             f'<a class="title" href="/job/{r["id"]}">{e(r["company"])}: {e(r["title"])}</a>')
    return (f'<div class="card">{title}<div class="meta">{e(r["location"] or "location not stated")} · '
            f'{e(_term(r))} · deadline {e(r["deadline"] or "none")} · match {match}</div>' + posted_html(r) +
            f'<div class="meta">True gaps: {e(", ".join(_gaps(r)) or "none")}</div>'
            + "".join(f'<span class="pill warn">{e(x)}</span>' for x in notes)
            + '<div class="btns">'
            + (f'<a class="btn" href="{pdf}" download="{Path(r["resume_path"]).name}">Download resume</a>' if pdf else "")
            + f'<a class="btn secondary" href="{e(r["url"])}" target="_blank" rel="noreferrer">Job link</a></div>'
            + f'<div class="btns"><form method="post" action="/job/{r["id"]}/applied"><button class="secondary">'
              f'Mark as applied</button></form><form method="post" action="/job/{r["id"]}/not-interested">'
              f'<button class="danger">Not interested</button></form>' + drop_form(r) + '</div></div>')


def drop_form(r) -> str:
    """Drop: the posting is closed or gone (or otherwise not worth it). Leaves New matches for good."""
    return (f'<form method="post" action="/job/{r["id"]}/drop"><button class="danger" title="Posting closed or '
            f'no longer available">Drop</button></form>')


SOURCE_LABELS = {"simplify": "SimplifyJobs", "hiringcafe": "HiringCafe", "boards": "Company board",
                 "manual": "Added by me"}


def source_label(r) -> str:
    return SOURCE_LABELS.get(r["source"], (r["source"] or "other").title())


def simple_card(r) -> str:
    """Home-screen card: company and role (tap for details), source, job link, resume download, Mark as applied."""
    pdf = file_url(r["resume_path"])
    tier = '<span class="pill good">Good match</span>' if r["match_tier"] == "good" else ""
    return (f'<div class="card"><span class="pill src">{e(source_label(r))}</span>{tier}'
            f'<a class="title" href="/job/{r["id"]}">{e(r["company"])}: {e(r["title"])}</a>'
            + posted_html(r) + '<div class="btns">'
            + f'<a class="btn secondary" href="{e(r["url"])}" target="_blank" rel="noreferrer">Job posting</a>'
            + (f'<a class="btn" href="{pdf}" download="{Path(r["resume_path"]).name}">Download resume</a>' if pdf else "")
            + f'<form method="post" action="/job/{r["id"]}/applied"><button class="secondary">Mark as applied'
              f'</button></form>' + drop_form(r) + '</div></div>')


def applied_card(r) -> str:
    pdf = file_url(r["resume_path"])
    return (f'<div class="card ok"><b>{e(r["company"])}</b>: {e(r["title"])}<div class="meta">'
            f'{e((r["applied_at"] or "")[:10]) or "date not recorded"} · {e(r["source"])}</div><div class="btns">'
            + (f'<a class="btn secondary" href="{pdf}">Resume</a>' if pdf else "")
            + f'<a class="btn secondary" href="{e(r["url"])}" target="_blank" rel="noreferrer">Job</a></div></div>')


@app.get("/", response_class=HTMLResponse)
def home(msg: str = ""):
    with conn() as c:
        s = sections(c)
        ready, target = today_ready(c)
    n = applied_counts(s["applied"])
    summary = (f'<div class="card today"><b>Today: {ready} of {target} ready</b></div>'
               f'<div class="card meta">Applied today: <b>{n["today"]}</b> · this week: <b>{n["week"]}</b> · '
               f'total: <b>{n["total"]}</b> · <a href="/history">History</a></div>')
    attention_html = "".join(f'<div class="card warn">{e(x)}</div>' for x in s["attention"])
    def day_block(d, rows) -> str:
        rows = sorted(rows, key=rank_key)                                             # best match first
        return (f'<h3>{e(day_label(d))}: {len(rows)} new role{"s" if len(rows) != 1 else ""}</h3>'
                + "".join(simple_card(r) for r in rows))

    new_html = "".join(day_block(d, rows) for d, rows in
                       group_by_day(s["new"], added_day)) \
        or '<div class="empty">No new matches right now.</div>'
    good_html = "".join(day_block(d, rows) for d, rows in
                        group_by_day(s["good"], added_day))
    applied_html = "".join(
        f'<h3>{e(day_label(d))}: {len(rows)} applied</h3>' + "".join(applied_card(r) for r in rows)
        for d, rows in group_by_day(s["applied"], lambda r: local_day(r["applied_at"]))) \
        or '<div class="empty">None yet.</div>'
    body = (summary + (f'<h2>Needs attention ({len(s["attention"])})</h2>{attention_html}' if s["attention"] else "")
            + f'<h2>Strong matches ({len(s["new"])})</h2>{new_html}'
            + (f'<h2>Good matches ({len(s["good"])})</h2><div class="meta">Fit 70 to 79, 6+ matched keywords, '
               f'clean eligibility. Added only on days with fewer than the daily minimum of strong matches.</div>'
               f'{good_html}'
               if s["good"] else "")
            + f'<details><summary><h2 style="display:inline">Applied ({len(s["applied"])})</h2></summary>'
              f'{applied_html}</details>')
    return page("Tailorbird", body, msg or None)


@app.get("/history", response_class=HTMLResponse)
def history_page():
    with conn() as c:
        rows = history(c)
    tr = "".join(f'<tr><td>{e(r["day"].strftime("%a, %b ") + str(r["day"].day))}</td><td>{r["found"]}</td>'
                 f'<td>{r["applied"]}</td><td>{r["not_interested"]}</td><td>{r["dropped"]}</td></tr>' for r in rows)
    tot = {k: sum(r[k] for r in rows) for k in ("found", "applied", "not_interested", "dropped")}
    body = (f'<h2>Last 30 days</h2><div class="card"><table class="hist"><tr><th>Date</th><th>New roles</th>'
            f'<th>Applied</th><th>Not interested</th><th>Dropped</th></tr>{tr}<tr><th>Total</th><th>{tot["found"]}</th>'
            f'<th>{tot["applied"]}</th><th>{tot["not_interested"]}</th><th>{tot["dropped"]}</th></tr></table>'
            '<p class="meta">Your time zone. New roles = matches added to your list that day (the day their tailored '
            'resume was first made).</p>'
            '</div>')
    return page("History", body)


@app.get("/job/{job_id}", response_class=HTMLResponse)
def job_page(job_id: int, msg: str = ""):
    with conn() as c:
        r = c.execute("SELECT j.*, a.status AS app_status, a.notes, a.resume_path, a.applied_at FROM jobs j "
                      "LEFT JOIN applications a ON a.job_id = j.id WHERE j.id = ?", (job_id,)).fetchone()
    if not r:
        return page("Not found", '<div class="card">No such job.</div>')
    if r["status"] == "applied":
        body = applied_card(r)
    elif r["status"] == "tailored" and r["resume_path"]:
        body = match_card(r, full=True)
    else:
        why = f' ({e(r["skip_reason"])})' if r["skip_reason"] else ""
        body = (f'<div class="card"><b>{e(r["company"])}</b><div>{e(r["title"])}</div><div class="meta">status: '
                f'{e(r["status"])}{why}</div><div class="btns"><a class="btn secondary" href="{e(r["url"])}" '
                f'target="_blank" rel="noreferrer">Job link</a></div></div>')
    return page(r["company"], body, msg or None)


def _back(job_id: int, msg: str) -> RedirectResponse:
    return RedirectResponse(f"/job/{job_id}?msg={quote(msg)}", status_code=303)


@app.post("/job/{job_id}/not-interested")
def not_interested(job_id: int):
    with conn() as c:
        try:
            apps.mark_skipped(c, job_id, "not interested (review app)")
        except ValueError as ex:
            return _back(job_id, str(ex))
    return RedirectResponse("/?msg=" + quote("Removed from New matches."), status_code=303)


@app.post("/job/{job_id}/drop")
def drop(job_id: int):
    with conn() as c:
        try:
            apps.mark_skipped(c, job_id, "dropped: posting closed or no longer available (review app)")
        except ValueError as ex:
            return _back(job_id, str(ex))
    return RedirectResponse("/?msg=" + quote("Dropped from New matches."), status_code=303)


@app.post("/job/{job_id}/applied")
def applied(job_id: int):
    with conn() as c:
        try:
            apps.mark_applied(c, job_id, "applied (review app)")
        except ValueError as ex:
            return _back(job_id, str(ex))
    return RedirectResponse("/?msg=" + quote("Moved to Applied."), status_code=303)


# ---------------------------------------------------------------- add a job ----

@app.get("/add", response_class=HTMLResponse)
def add_form():
    term_options = "".join(f"<option>{targets.year()} - {s.title()}</option>" for s in targets.seasons())
    return page("Add a job", f"""<div class="card"><form method="post" action="/add">
<label>Job link</label><input name="url" type="url" required>
<label>Company</label><input name="company" required>
<label>Job title</label><input name="title" required>
<label>Term (optional)</label><select name="term"><option value="">Not stated</option>
{term_options}</select>
<label>Job description (paste the full text)</label><textarea name="description" rows="12" required></textarea>
<div class="btns"><button>Check and tailor</button></div>
<p class="meta">The link is only stored. Tailorbird never opens LinkedIn pages.</p></form></div>""")


def add_job(c, url: str, company: str, title: str, description: str, term: str = "") -> dict | None:
    """Run a pasted job through the normal filters and match. Returns the stored row (None if a duplicate)."""
    host = (urlparse(url).hostname or "").lower()
    linkedin = host == "linkedin.com" or host.endswith(".linkedin.com")
    st = {"_label": "Added by hand", "job_type": "Internship"}
    if term:
        st["work_term"] = term
    from tailorbird.pipeline import load_known
    known = load_known(c)
    job = RawJob(source="manual", company=company.strip(), title=title.strip(), url=url.strip(),
                 external_id=hashlib.sha1(url.strip().encode()).hexdigest()[:12],
                 ats="linkedin_only" if linkedin else web.ats_for(url), application_method=f"Link: {url}",
                 description=description.strip(), structured=st)
    if known.has_title(job.company, job.title):
        return None
    return process(c, job, KeywordMatcher(), known)


def start_tailoring(job_id: int) -> Path:
    log = PROJECT_ROOT / "logs" / f"tailor_{job_id}.log"
    log.parent.mkdir(exist_ok=True)
    with open(log, "w") as fh:
        subprocess.Popen([sys.executable, "-m", "tailorbird.tailor", "--jobs", str(job_id)], cwd=PROJECT_ROOT,
                         stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    return log


@app.post("/add")
def add(url: str = Form(...), company: str = Form(...), title: str = Form(...), description: str = Form(...),
        term: str = Form("")):
    with conn() as c:
        row = add_job(c, url, company, title, description, term)
    if row is None:
        return RedirectResponse("/?msg=" + quote("Already in Tailorbird (same company and title)."), status_code=303)
    if row["status"] == "skipped":
        return _back(row["id"], f"Skipped by the filters: {row['skip_reason']}")
    start_tailoring(row["id"])
    return _back(row["id"], f"Passed the filters (match {row['match_projected'] or 0:.0f}%). Tailoring started; "
                            "refresh in a few minutes.")


# --------------------------------------------------------------------- files ----

@app.get("/file")
def serve_file(p: str):
    path = (PROJECT_ROOT / p).resolve()
    roots = [(PROJECT_ROOT / r).resolve() for r in FILE_ROOTS]
    if not any(path.is_relative_to(root) for root in roots) or not path.is_file():
        return Response("Not found", status_code=404)
    # Send the real file name (e.g. Jordan_Lee_<Role>_<Company>_<ShortID>.pdf), so a phone saves it under
    # that name instead of "file".
    return FileResponse(path, filename=path.name, content_disposition_type="inline")


# ---------------------------------------------------------------------- main ----

def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))     # no packet is sent; this only picks the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main(argv: list[str] | None = None) -> int:
    import argparse
    import uvicorn
    ap = argparse.ArgumentParser(prog="python -m tailorbird.review_app")
    ap.add_argument("--demo", action="store_true", help="show the sample data (demo/), on this computer only")
    ap.add_argument("--port", type=int, default=PORT, help=f"port to listen on (default {PORT})")
    args = ap.parse_args(argv)
    port = args.port
    _cfg.update(load_config(demo=args.demo))
    if args.demo:
        from tailorbird import demo
        _cfg["db_path"] = demo.build()
        print(f"Tailorbird review app (DEMO DATA)\n  http://127.0.0.1:{port}  password: demo-password\n  Ctrl-C to stop.")
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
        return 0
    ip = lan_ip()
    print(f"Tailorbird review app\n  on this computer: http://127.0.0.1:{port}\n  on your phone:    http://{ip}:{port}"
          f"\n  (same Wi-Fi; password is TAILORBIRD_REVIEW_PASSWORD in .env). Ctrl-C to stop.")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
