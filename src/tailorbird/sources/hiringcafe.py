"""Source: HiringCafe, through its public MCP server (https://hiringcafe.com/api/mcp; no account needed).

Runs a fixed set of searches for US internships that offer visa sponsorship and need no security
clearance, then reads each new posting's full description with get_job_details. Read-only: only the
search_jobs and get_job_details tools are called.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit, urlunsplit

from tailorbird.models import Known, RawJob, SourceResult
from tailorbird.sources import web

log = logging.getLogger(__name__)

NAME = "hiringcafe"
MCP_URL = "https://hiringcafe.com/api/mcp"
SEARCHES = [
    "software engineer intern", "software engineering co-op", "backend engineer intern",
    "full stack engineer intern", "data engineer intern", "data science intern", "data analyst intern",
    "analytics intern", "machine learning intern", "AI engineer intern",
]
FILTERS = {"employment_types": ["Internship"], "location": "United States",
           "benefits_and_perks": ["visa_sponsorship"], "security_clearances": ["None"],
           "limit": 25, "max_per_company": 2}


class MCPClient:
    def __init__(self, url: str = MCP_URL):
        self.url, self.session, self._id = url, None, 0

    def _rpc(self, method: str, params: dict) -> dict:
        self._id += 1
        headers = {"Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        raw = web.http_get(self.url, accept="application/json, text/event-stream", data=body, headers=headers)
        text = raw.decode("utf-8", "replace")
        if text.lstrip().startswith("event:") or text.lstrip().startswith("data:"):
            text = next(l[5:].strip() for l in text.splitlines() if l.startswith("data:"))
        msg = json.loads(text)
        if "error" in msg:
            raise web.FetchError(f"HiringCafe MCP error: {msg['error']}")
        return msg["result"]

    def start(self) -> None:
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "tailorbird", "version": "0.1"}})

    def call(self, tool: str, args: dict) -> str:
        r = self._rpc("tools/call", {"name": tool, "arguments": args})
        if r.get("isError"):
            raise web.FetchError(f"HiringCafe {tool} failed: {r.get('content')}")
        return "\n".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")


def clean_url(url: str) -> str:
    """Drop the tracking query so the same posting always has the same URL."""
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def _field(block: str, name: str) -> str | None:
    m = re.search(rf"^\s*-\s*\*\*{re.escape(name)}:\*\*\s*(.+)$", block, re.M)
    return m.group(1).strip() if m else None


def parse_search(md: str) -> list[dict]:
    out = []
    for block in re.split(r"\n-{3,}\n", md):
        m = re.search(r"^#{2,3}\s*\[(.+?)\]\((\S+?)\)", block, re.M)
        jid = _field(block, "Job ID")
        if not (m and jid):
            continue
        comp = re.search(r"^\*\*(.+?)\*\*\s*$", block, re.M)
        out.append({"id": jid, "title": m.group(1).strip(), "url": clean_url(m.group(2)),
                    "company": comp.group(1).strip() if comp else "", "location": _field(block, "Location"),
                    "posted": _field(block, "Posted"), "employment": _field(block, "Employment type")})
    return out


def parse_details(md: str) -> dict:
    desc = md.split("## Full description", 1)[1].strip() if "## Full description" in md else ""
    return {"description": desc, "clearance": _field(md, "Security clearance"),
            "employment": _field(md, "Employment type"), "category": _field(md, "Category"),
            "tools": _field(md, "Technical tools")}


def to_job(hit: dict, det: dict) -> RawJob:
    st = {"job_type": hit.get("employment") or det.get("employment") or "Internship", "_label": "HiringCafe",
          "hiringcafe_category": det.get("category"), "hiringcafe_tools": det.get("tools"),
          "security_clearance": det.get("clearance")}
    if det.get("clearance") and det["clearance"].lower() not in ("none", "not mentioned"):
        st["title_only_skip"] = f"Requires a security clearance (HiringCafe: {det['clearance']})"
    return RawJob(source=NAME, company=hit["company"], title=hit["title"], url=hit["url"], external_id=hit["id"],
                  ats="other", location=hit.get("location"), posted_date=(hit.get("posted") or "")[:10] or None,
                  application_method=f"Company website via HiringCafe: {hit['url']}",
                  description=det.get("description") or "", structured=st)


def fetch(known: Known, limit: int = 150, full_scan: bool = False, emit=None, update=None,
          client: MCPClient | None = None) -> SourceResult:
    res = SourceResult(NAME)
    live = client is None
    client = client or MCPClient()
    client.start()
    hits: dict[str, dict] = {}
    for q in SEARCHES:
        try:
            for h in parse_search(client.call("search_jobs", {"search": q, **FILTERS})):
                hits.setdefault(h["id"], h)
        except web.FetchError as e:
            res.messages.append(f"Search '{q}' failed: {e}")
        if live:
            web.pause(0.5, 1.5)
    res.messages.append(f"{len(SEARCHES)} searches (US internships, visa sponsorship, no clearance): "
                        f"{len(hits)} distinct postings")
    fetched = 0
    for h in sorted(hits.values(), key=lambda h: h.get("posted") or "", reverse=True):
        res.seen += 1
        if known.has(NAME, h["url"], h["id"]) or known.has_title(h["company"], h["title"]):
            res.already_known += 1
            continue
        if fetched >= limit:
            continue
        try:
            det = parse_details(client.call("get_job_details", {"job_id": h["id"]}))
        except web.FetchError as e:
            log.info("hiringcafe: no details for %s (%s)", h["id"], e)
            det = {}
        fetched += 1
        job = to_job(h, det)
        emit(job) if emit else res.jobs.append(job)
        if live:
            web.pause()
    return res
