"""Small read-only HTTP helpers shared by the web sources (SimplifyJobs, HiringCafe), plus public
job-board APIs used to fetch a posting's full description from its application link.

Only public, unauthenticated endpoints are used. Nothing is ever posted to an application form here.
"""

from __future__ import annotations

import html
import json
import logging
import random
import re
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

log = logging.getLogger(__name__)


def html_to_text(s: str | None) -> str:
    """Plain text from a posting's HTML: line breaks kept, tags dropped, entities decoded."""
    if not s:
        return ""
    s = re.sub(r"(?i)<\s*br\s*/?>|</\s*(p|div|li|h\d|tr)\s*>", "\n", s)
    s = re.sub(r"(?i)<\s*li[^>]*>", "- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()

USER_AGENT = "tailorbird/0.1 (personal internship search)"
TIMEOUT = 25
NEVER_HOSTS = ("linkedin.com",)          # never touch linkedin.com (its terms forbid automated access)
SHORTENERS = ("bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "lnkd.in", "rebrand.ly", "shorturl.at")


class FetchError(Exception):
    pass


def allowed_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host or urlparse(url).scheme != "https":
        return False
    return not any(host == h or host.endswith("." + h) for h in NEVER_HOSTS + SHORTENERS)


_ROBOTS: dict[str, "urllib.robotparser.RobotFileParser | None"] = {}


def robots_allowed(url: str) -> bool:
    """True if the host's robots.txt lets Tailorbird's user agent fetch this URL (cached per host).

    Follows the robots.txt standard (RFC 9309): a 401/403 for robots.txt means "don't crawl"; a missing file (404) or
    an unreachable one means no restrictions were published."""
    import urllib.robotparser
    parts = urlparse(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in _ROBOTS:
        rp = urllib.robotparser.RobotFileParser(origin + "/robots.txt")
        try:
            req = urllib.request.Request(origin + "/robots.txt", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                rp.parse(r.read().decode("utf-8", "replace").splitlines())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                rp.disallow_all = True
            else:
                rp.allow_all = True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            rp.allow_all = True
        _ROBOTS[origin] = rp
    return _ROBOTS[origin].can_fetch(USER_AGENT, url)


RETRIES = 2          # dropped connections and timeouts are tried again, with a short wait
RETRY_WAIT = 5.0


def http_get(url: str, accept: str = "*/*", data: bytes | None = None, headers: dict | None = None) -> bytes:
    if not allowed_url(url):
        raise FetchError(f"not fetched (blocked or non-https host): {url}")
    if not robots_allowed(url):
        raise FetchError(f"not fetched (robots.txt disallows it): {url}")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": accept,
                                                          **(headers or {})})
    last = None
    for attempt in range(RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:     # the server answered (404, 403...): retrying won't help
            raise FetchError(f"{type(e).__name__}: {e}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:   # reset, timeout, network not up yet
            last = e
            if attempt < RETRIES:
                time.sleep(RETRY_WAIT * (attempt + 1))
    raise FetchError(f"{type(last).__name__}: {last}") from last


def get_json(url: str, **kw):
    return json.loads(http_get(url, accept="application/json", **kw))


def pause(lo: float = 1.0, hi: float = 3.0) -> None:
    time.sleep(random.uniform(lo, hi))


def ats_for(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for ats, dom in (("greenhouse", "greenhouse.io"), ("lever", "lever.co"), ("ashby", "ashbyhq.com"),
                     ("workday", "myworkdayjobs.com")):
        if host.endswith(dom):
            return ats
    return "other"


# ------------------------------------------------------- job descriptions ----

_ashby_cache: dict[str, list] = {}


def _greenhouse(u) -> str | None:
    m = re.match(r"/(?:embed/job_app\?for=)?([^/?]+)/jobs/(\d+)", u.path)
    board, jid = (m.group(1), m.group(2)) if m else (None, None)
    if not m:
        q = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p)
        board, jid = q.get("for"), q.get("token") or q.get("gh_jid")
    if not (board and jid):
        return None
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}")
    return html_to_text(html.unescape(d.get("content") or ""))


def _lever(u) -> str | None:
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    d = get_json(f"https://api.lever.co/v0/postings/{parts[0]}/{parts[1]}")
    lists = "\n".join(f"{x.get('text', '')}\n{html_to_text(x.get('content'))}" for x in d.get("lists") or [])
    return "\n".join(filter(None, [d.get("descriptionPlain"), lists, d.get("additionalPlain")]))


def _ashby(u) -> str | None:
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    org, jid = parts[0], parts[1]
    if org not in _ashby_cache:
        _ashby_cache[org] = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(org)}").get("jobs", [])
    for j in _ashby_cache[org]:
        if j.get("id") == jid:
            return j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))
    return None


def _workday(u) -> str | None:
    tenant = u.hostname.split(".")[0]
    parts = [p for p in u.path.split("/") if p]
    if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]):
        parts = parts[1:]
    if "job" not in parts:
        return None
    i = parts.index("job")
    site = parts[i - 1] if i > 0 else None
    if not site:
        return None
    path = "/".join(parts[i:])
    d = get_json(f"https://{u.hostname}/wday/cxs/{tenant}/{site}/{path}")
    return html_to_text((d.get("jobPostingInfo") or {}).get("jobDescription"))


def _smartrecruiters(u) -> str | None:
    # api.smartrecruiters.com's robots.txt allows only LinkedIn's crawler ("User-agent: * / Disallow: /"), so
    # Tailorbird does not call it. These postings keep whatever the source listed; you open the link.
    return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    jid = parts[1].split("-")[0]
    d = get_json(f"https://api.smartrecruiters.com/v1/companies/{parts[0]}/postings/{jid}")
    secs = (d.get("jobAd") or {}).get("sections") or {}
    return "\n\n".join(html_to_text((secs.get(k) or {}).get("text")) for k in
                       ("companyDescription", "jobDescription", "qualifications", "additionalInformation"))


def _generic(url) -> str | None:
    """Employer pages: use the schema.org JobPosting JSON-LD if the page has one (works without JavaScript)."""
    page = http_get(url, accept="text/html").decode("utf-8", "replace")
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                return html_to_text(html.unescape(item["description"]))
    return None


def fetch_description(url: str) -> tuple[str, str]:
    """(description text, how it was fetched). Raises FetchError if the link may not be followed."""
    if not allowed_url(url):
        raise FetchError("link not followed (LinkedIn, shortener or non-https)")
    u = urlparse(url)
    host = u.hostname.lower()
    for dom, fn, name in (("greenhouse.io", _greenhouse, "greenhouse api"), ("lever.co", _lever, "lever api"),
                          ("ashbyhq.com", _ashby, "ashby api"), ("myworkdayjobs.com", _workday, "workday api"),
                          ("smartrecruiters.com", _smartrecruiters, "smartrecruiters api")):
        if host.endswith(dom):
            text = fn(u)
            if text and text.strip():
                return text.strip(), name
            break
    text = _generic(url)
    return (text.strip(), "page json-ld") if text else ("", "none")
