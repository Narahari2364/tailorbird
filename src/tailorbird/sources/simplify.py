"""Source: the SimplifyJobs internship list on GitHub (e.g. github.com/SimplifyJobs/Summer2027-Internships).

Reads the repo's public data file (config/sources.json "simplify_data_url"), keeps active listings for the
terms in config/targets.json, software, data and AI/ML roles in the US, then fetches each posting's full description from its
application link (public Greenhouse / Lever / Ashby / Workday / SmartRecruiters APIs, or the page's
JobPosting data). Read-only. LinkedIn links are never followed.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from tailorbird import targets
from tailorbird.models import Known, RawJob, SourceResult
from tailorbird.sources import web

log = logging.getLogger(__name__)

NAME = "simplify"
DATA_URL = targets.sources()["simplify_data_url"]
CATEGORIES = {"Software", "Software Engineering", "AI/ML/Data", "Data Science, AI & Machine Learning"}


def wanted_terms() -> list[str]:
    """SimplifyJobs term names for your seasons, in priority order, e.g. ["Spring 2027", "Summer 2027"]."""
    return [targets.season_label(s) for s in targets.seasons()]

_US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
    "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR".split())


_FOREIGN = re.compile(
    r"\b(?:canada|uk|united kingdom|england|london|ireland|germany|france|netherlands|spain|italy|switzerland|"
    r"poland|sweden|denmark|israel|india|china|japan|korea|singapore|taiwan|hong kong|australia|mexico|brazil|"
    r"vietnam|philippines|romania|czech|portugal|belgium|austria|finland|norway|uae|dubai)\b"
    r"|,\s*(?:ON|BC|QC|AB|MB|NS|NB|SK|NL|PE)\b", re.I)


def in_us(locations: list[str]) -> bool:
    """False only when every listed location is clearly outside the US (Simplify writes "NYC", "SF", ...)."""
    if not locations:
        return True
    return not all(_FOREIGN.search(loc) for loc in locations)


def work_term(terms: list[str]) -> str | None:
    """Your highest-priority season among the listing's terms, as "2027 - Spring"."""
    for name in wanted_terms():
        if name in terms:
            season, year = name.split()
            return f"{year} - {season}"
    return None


def select(listings: list[dict]) -> tuple[list[dict], dict]:
    """Listings worth a look, your first-priority term first, then newest. Also returns counts of what was
    dropped."""
    want = wanted_terms()
    dropped = {"inactive": 0, "other term": 0, "other category": 0}
    keep = []
    for x in listings:
        if not (x.get("active") and x.get("is_visible", True)):
            dropped["inactive"] += 1
        elif not set(want) & set(x.get("terms") or []):
            dropped["other term"] += 1
        elif x.get("category") not in CATEGORIES:
            dropped["other category"] += 1
        else:
            keep.append(x)
    def prio(x):
        terms = x.get("terms") or []
        return min((want.index(t) for t in terms if t in want), default=len(want))
    keep.sort(key=lambda x: (prio(x), -(x.get("date_posted") or 0)))
    return keep, dropped


def to_job(x: dict, description: str = "", fetched: str = "") -> RawJob:
    posted = x.get("date_posted")
    st = {"work_term": work_term(x.get("terms") or []), "job_type": "Internship",
          "simplify_terms": x.get("terms"), "simplify_category": x.get("category"),
          "degrees": x.get("degrees"), "description_from": fetched, "_label": "SimplifyJobs"}
    sp = x.get("sponsorship") or ""
    if sp == "Does Not Offer Sponsorship":
        st["visa_sponsorship"] = "No sponsorship"
    elif sp == "U.S. Citizenship is Required":
        st["work_authorization"] = "U.S. citizenship is required"
    elif sp == "Offers Sponsorship":
        st["visa_sponsorship"] = "Yes"
    return RawJob(source=NAME, company=x.get("company_name") or "", title=x.get("title") or "",
                  url=x["url"], external_id=x["id"], ats=web.ats_for(x["url"]),
                  location="; ".join(x.get("locations") or []) or None,
                  posted_date=datetime.fromtimestamp(posted, timezone.utc).date().isoformat() if posted else None,
                  application_method=f"Company website: {x['url']}", description=description, structured=st)


def fetch(known: Known, limit: int = 150, full_scan: bool = False, emit=None, update=None,
          listings: list[dict] | None = None, get_description=None) -> SourceResult:
    res = SourceResult(NAME)
    if listings is None:
        listings = web.get_json(DATA_URL)
    get_description = get_description or web.fetch_description
    keep, dropped = select(listings)
    res.messages.append(f"{len(listings)} listings in the file; {len(keep)} active {'/'.join(wanted_terms())} "
                        f"software/data/AI roles ({', '.join(f'{v} {k}' for k, v in dropped.items())} left out)")
    fetched = no_desc = waiting = 0
    for x in keep:
        res.seen += 1
        if known.has(NAME, x.get("url"), x.get("id")) or known.has_title(x.get("company_name"), x.get("title")):
            res.already_known += 1
            continue
        if not in_us(x.get("locations") or []):
            job = to_job(x)
            job.structured["title_only_skip"] = f"Outside the US ({'; '.join(x.get('locations') or [])})"
            emit(job) if emit else res.jobs.append(job)
            continue
        if fetched >= limit:
            waiting += 1       # picked up on the next run
            continue
        desc, how = "", "none"
        try:
            desc, how = get_description(x["url"])
        except Exception as e:     # one bad link must not stop the run
            how = f"failed: {str(e)[:120]}"
            log.info("simplify: no description for %s (%s)", x["url"], e)
        fetched += 1
        if not desc:
            no_desc += 1
        job = to_job(x, desc, how)
        emit(job) if emit else res.jobs.append(job)
        if get_description is web.fetch_description:
            web.pause()
    res.messages.append(f"Fetched {fetched} descriptions ({no_desc} had none: page needs JavaScript or link "
                        f"failed). {waiting} postings still waiting for a later run.")
    return res
