"""Source: company job boards on Greenhouse, Lever, Ashby and Workday (public, read-only job lists, no login).

Workday boards are written "tenant|wdN|site" (from the company's myworkdayjobs.com address) and searched for
"intern" through the same public job list the company's own careers page uses. Every host's robots.txt allows
these paths; job boards that disallow automated access (SmartRecruiters, for example) are not used.

Which boards: config/companies.json (committed seed list) plus data/companies_auto.json (git-ignored), which
gains every Greenhouse / Lever / Ashby board seen in other sources' job links. Each board's job list is one
request; only internship / co-op titles in the US that Tailorbird has not seen yet get their full description
fetched. The usual filters, eligibility checks and match scoring then run on each one.
"""

from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from tailorbird import targets
from tailorbird.config import DATA_DIR, PROJECT_ROOT
from tailorbird.models import Known, RawJob, SourceResult
from tailorbird.sources import web
from tailorbird.sources.simplify import in_us

log = logging.getLogger(__name__)

NAME = "boards"
SEED_PATH = PROJECT_ROOT / "config" / "companies.json"
AUTO_PATH = DATA_DIR / "companies_auto.json"
ATS = ("greenhouse", "lever", "ashby", "workday")
WORKDAY_PAGES = 5                 # 20 postings per page: at most 100 "intern" search results per company per run

INTERN = re.compile(r"\b(intern|interns|internship|co-?op)\b", re.I)


def _other_term() -> re.Pattern:
    """Titles that name a term you don't target: an excluded season (config/targets.json) or another year."""
    yr = targets.year()
    seasons = [s for s in targets.excluded_seasons()] + (["autumn"] if "fall" in targets.excluded_seasons() else [])
    years = "|".join(str(y) for y in (yr - 1, yr + 1, yr + 2))
    parts = ([rf"\b({'|'.join(seasons)})\b"] if seasons else []) + [rf"\b({years})\b"]
    return re.compile("|".join(parts), re.I)


_SEASON_WORDS = {"spring": "spring|january|winter", "summer": "summer", "fall": "fall|autumn|september",
                 "winter": "winter|january"}


def _season_re(season: str) -> re.Pattern:
    yy, words = str(targets.year())[2:], _SEASON_WORDS.get(season, season)
    return re.compile(rf"\b({words})\s*(?:20)?{yy}\b|\b20{yy}\s+({words})\b", re.I)


# Cities and country codes that show up on company boards outside the US. A US state in the location wins
# ("Dublin, OH" is in the US; "Dublin" or "Dublin, IE" is not).
_ABROAD = re.compile(r"\b(dublin|zurich|z\u00fcrich|london|toronto|vancouver|montreal|paris|berlin|munich|amsterdam|"
                     r"tokyo|seoul|bangalore|bengaluru|hyderabad|pune|sydney|melbourne|tel aviv|warsaw|krakow|prague|"
                     r"lisbon|madrid|barcelona|stockholm|copenhagen|oslo|helsinki|sao paulo|s\u00e3o paulo|mexico city|"
                     r"shanghai|beijing|shenzhen|singapore|hong kong|taipei|cambridge, uk|armenia|yerevan|basel|noida|gurgaon|"
                     r"gurugram|chennai|mumbai|delhi|reading, uk|edinburgh|cork|belfast|haifa|herzliya|yokneam)\b"
                     r"|,\s*(IE|CH|UK|GB|DE|FR|NL|JP|KR|IN|AU|IL|PL|CZ|PT|ES|SE|DK|NO|FI|BR|MX|CN|SG|HK|TW|CA)\s*$", re.I)
_US_STATE = re.compile(r",\s*(A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|"
                       r"S[CD]|T[NX]|UT|V[AT]|W[AIVY])\b|\b(USA|United States|U\.S\.)\b")


# --------------------------------------------------------------------------- which boards

def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    return data.get("companies", []) if isinstance(data, dict) else data


def boards() -> list[dict]:
    """Seed boards first, then auto-added ones; one entry per (ats, board)."""
    seen, out = set(), []
    for c in _read(SEED_PATH) + _read(AUTO_PATH):
        key = (c.get("ats"), str(c.get("board") or "").lower())
        if key[0] in ATS and key[1] and key not in seen:
            seen.add(key)
            out.append(c)
    return out


def board_from_url(url: str | None) -> tuple[str, str] | None:
    """(ats, board slug) for a Greenhouse / Lever / Ashby / Workday job link, else None."""
    if not url:
        return None
    u = urlparse(url)
    host, parts = (u.hostname or "").lower(), [p for p in u.path.split("/") if p]
    if host.endswith("greenhouse.io"):
        q = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p)
        slug = q.get("for") or (parts[0] if parts and parts[0] not in ("embed", "v1") else None)
        return ("greenhouse", slug.lower()) if slug else None
    if host == "jobs.lever.co" and parts:
        return ("lever", parts[0].lower())
    if host == "jobs.ashbyhq.com" and parts:
        return ("ashby", parts[0].lower())
    m = re.match(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$", host)
    if m:
        rest = parts[1:] if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]) else parts
        if rest and rest[0] != "job" and "job" in rest:
            return ("workday", f"{m.group(1)}|{m.group(2)}|{rest[0]}")
    return None


def auto_add(conn: sqlite3.Connection) -> int:
    """Add every board seen in other sources' links to data/companies_auto.json. Returns how many were new."""
    have = {(c.get("ats"), str(c.get("board")).lower()) for c in _read(SEED_PATH) + _read(AUTO_PATH)}
    auto = _read(AUTO_PATH)
    added = 0
    for company, url, source in conn.execute("SELECT company, url, source FROM jobs WHERE source != ? "
                                             "AND ats IN ('greenhouse', 'lever', 'ashby', 'workday')", (NAME,)):
        b = board_from_url(url)
        if b and (b[0], b[1].lower()) not in have:
            have.add((b[0], b[1].lower()))
            auto.append({"name": company, "ats": b[0], "board": b[1], "added_from": source,
                         "added": targets.today().isoformat()})
            added += 1
    if added:
        AUTO_PATH.parent.mkdir(parents=True, exist_ok=True)
        AUTO_PATH.write_text(json.dumps({"_note": "Boards found in other sources' job links (Tailorbird adds these "
                                                  "automatically). Move one to config/companies.json to keep it.",
                                         "companies": auto}, indent=1) + "\n")
    return added


# --------------------------------------------------------------------------- reading one board

def _term(text: str) -> str | None:
    """Your highest-priority season named in the text, as "2027 - Spring"."""
    for season in targets.seasons():
        if _season_re(season).search(text):
            return f"{targets.year()} - {season.title()}"
    return None


def _date(value) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):                       # Lever: milliseconds since 1970
        return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()
    return str(value)[:10]


def listings(entry: dict, get_json=web.get_json) -> list[dict]:
    """The board's postings as {id, title, location, url, posted, description (may be empty)}."""
    ats, slug = entry["ats"], quote(str(entry["board"]))
    out = []
    if ats == "greenhouse":
        for j in get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs").get("jobs", []):
            out.append({"id": str(j["id"]), "title": j.get("title", ""), "location": (j.get("location") or {}).get("name"),
                        "url": j.get("absolute_url") or f"https://boards.greenhouse.io/{slug}/jobs/{j['id']}",
                        "posted": _date(j.get("first_published") or j.get("updated_at")), "description": ""})
    elif ats == "lever":
        for j in get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json") or []:
            lists = "\n".join(f"{x.get('text', '')}\n{web.html_to_text(x.get('content'))}" for x in j.get("lists") or [])
            cat = j.get("categories") or {}
            out.append({"id": j["id"], "title": j.get("text", ""), "location": cat.get("location"),
                        "url": j.get("hostedUrl"), "posted": _date(j.get("createdAt")),
                        "description": "\n".join(filter(None, [j.get("descriptionPlain"), lists, j.get("additionalPlain")]))})
    elif ats == "workday":
        out = workday_listings(entry, get_json)
    elif ats == "ashby":
        for j in get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}").get("jobs", []):
            out.append({"id": j["id"], "title": j.get("title", ""), "location": j.get("location"),
                        "url": j.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}/{j['id']}",
                        "posted": _date(j.get("publishedAt")),
                        "description": j.get("descriptionPlain") or web.html_to_text(j.get("descriptionHtml"))})
    return out


def _workday_parts(board: str) -> tuple[str, str, str]:
    tenant, wd, site = str(board).split("|")
    return tenant, wd, site


def _workday_posted(text: str | None) -> str | None:
    """"Posted Today" / "Posted Yesterday" / "Posted 3 Days Ago" / "Posted 30+ Days Ago" -> a date."""
    from datetime import date, timedelta
    t = (text or "").lower()
    if "today" in t:
        return targets.today().isoformat()
    if "yesterday" in t:
        return (targets.today() - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s+days?", t)
    return (targets.today() - timedelta(days=int(m.group(1)))).isoformat() if m else None


def workday_in_us(location: str | None, path: str) -> bool:
    """Workday lists "2 Locations" for multi-site jobs; the job address starts with the first site, e.g.
    /job/US-CA-Santa-Clara/... or /job/Armenia-Yerevan/... Only US sites count."""
    from tailorbird.sources.simplify import _FOREIGN
    loc = location or ""
    if _US_STATE.search(loc) or re.search(r"\b(US|USA|United States)\b", loc):
        return True
    seg = path.split("/job/", 1)[-1].split("/", 1)[0] if "/job/" in path else ""
    if seg.startswith(("US-", "USA", "United-States")):
        return True
    words = seg.replace("-", " ")
    return not any(rx.search(t) for rx in (_ABROAD, _FOREIGN) for t in (words, loc))


def workday_listings(entry: dict, get_json=web.get_json) -> list[dict]:
    tenant, wd, site = _workday_parts(entry["board"])
    host = f"https://{tenant}.{wd}.myworkdayjobs.com"
    out, seen = [], set()
    for page in range(WORKDAY_PAGES):
        body = json.dumps({"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": "intern"}).encode()
        d = get_json(f"{host}/wday/cxs/{tenant}/{site}/jobs", data=body, headers={"Content-Type": "application/json"})
        posts = d.get("jobPostings") or []
        for j in posts:
            path = j.get("externalPath") or ""
            if not path or path in seen:
                continue
            seen.add(path)
            out.append({"id": path.rsplit("_", 1)[-1] if "_" in path else path, "title": j.get("title", ""),
                        "location": j.get("locationsText"), "url": f"{host}/{site}{path}",
                        "posted": _workday_posted(j.get("postedOn")), "description": "", "_path": path,
                        "_us": workday_in_us(j.get("locationsText"), path)})
        if len(posts) < 20 or (page + 1) * 20 >= (d.get("total") or 0):
            break
    return out


def workday_description(entry: dict, path: str, get_json=web.get_json) -> str:
    tenant, wd, site = _workday_parts(entry["board"])
    d = get_json(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{path}")
    return web.html_to_text((d.get("jobPostingInfo") or {}).get("jobDescription"))


def greenhouse_description(slug: str, job_id: str, get_json=web.get_json) -> str:
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{quote(slug)}/jobs/{job_id}")
    return web.html_to_text(html.unescape(d.get("content") or ""))


def abroad(title: str, location: str | None) -> bool:
    loc = location or ""
    if _US_STATE.search(loc):
        return False
    if loc and not in_us([loc]):
        return True
    return bool(_ABROAD.search(loc) or _ABROAD.search(re.sub(r"[()]", ",", title or "")))


def wanted(title: str, location: str | None) -> str | None:
    """None if this posting is worth reading; otherwise why not (cheap checks on the list only)."""
    if not INTERN.search(title or ""):
        return "not an internship or co-op"
    if _other_term().search(title or ""):
        return "other term in the title"
    if abroad(title, location):
        return "outside the US"
    return None


def to_job(entry: dict, x: dict, description: str) -> RawJob:
    st = {"job_type": "Co-op" if re.search(r"co-?op", x["title"], re.I) else "Internship",
          "_label": "Company board", "board": f"{entry['ats']}:{entry['board']}"}
    term = _term(f"{x['title']}\n{description[:3000]}")
    if term:
        st["work_term"] = term
    return RawJob(source=NAME, company=entry.get("name") or entry["board"], title=x["title"], url=x["url"],
                  external_id=f"{entry['ats']}:{entry['board']}:{x['id']}", ats=entry["ats"], location=x["location"],
                  posted_date=x["posted"], application_method=f"Company website: {x['url']}",
                  description=description, structured=st)


# --------------------------------------------------------------------------- the source

def fetch(known: Known, limit: int = 150, full_scan: bool = False, emit=None, update=None,
          get_json=None, conn: sqlite3.Connection | None = None, pause=None) -> SourceResult:
    res = SourceResult(NAME)
    get_json = get_json or web.get_json
    pause = pause or (web.pause if get_json is web.get_json else (lambda: None))
    if conn is None:
        from tailorbird.db import init_db
        conn = init_db()
    added = auto_add(conn)
    entries = boards()
    res.messages.append(f"{len(entries)} company boards ({added} added today from other sources' links)")
    fetched = failed = 0
    for entry in entries:
        if fetched >= limit:
            break
        try:
            posts = listings(entry, get_json)
        except Exception as e:          # one broken board must not stop the rest
            failed += 1
            log.info("boards: %s %s failed: %s", entry["ats"], entry["board"], e)
            continue
        for x in posts:
            ext = f"{entry['ats']}:{entry['board']}:{x['id']}"
            if wanted(x["title"], x["location"]) or x.get("_us") is False:
                continue
            res.seen += 1
            company = entry.get("name") or entry["board"]
            if known.has(NAME, x["url"], ext) or known.has(NAME, None, ext) or known.has_title(company, x["title"]) \
                    or (x["url"] and x["url"] in known.urls):
                res.already_known += 1
                continue
            if fetched >= limit:
                break
            desc = x["description"]
            if not desc and entry["ats"] in ("greenhouse", "workday"):
                try:
                    desc = (greenhouse_description(str(entry["board"]), x["id"], get_json) if entry["ats"] == "greenhouse"
                            else workday_description(entry, x["_path"], get_json))
                except Exception as e:
                    log.info("boards: no description for %s (%s)", x["url"], e)
                pause()
            fetched += 1
            job = to_job(entry, x, desc)
            emit(job) if emit else res.jobs.append(job)
        pause()
    res.messages.append(f"Read {fetched} new internship/co-op postings; {failed} boards failed to load.")
    return res
