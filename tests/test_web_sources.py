import pytest
"""SimplifyJobs and HiringCafe sources: selection, parsing, dedupe and filtering (no network)."""

from tailorbird.keywords import KeywordMatcher
from tailorbird.models import Known, title_key
from tailorbird.pipeline import process
from tailorbird.db import init_db
from tailorbird.sources import hiringcafe, simplify, web


def _listing(**kw):
    x = {"id": "abc", "company_name": "Acme Photonics", "title": "Software Engineer Intern", "active": True,
         "is_visible": True, "terms": ["Summer 2027"], "category": "Software", "date_posted": 1797895714,
         "url": "https://job-boards.greenhouse.io/acme/jobs/1", "locations": ["Boston, MA"], "sponsorship": "Other"}
    x.update(kw)
    return x


def test_select_keeps_active_2027_software_and_puts_spring_first():
    rows = [_listing(id="1"), _listing(id="2", active=False), _listing(id="3", terms=["Summer 2026"]),
            _listing(id="4", category="Hardware"), _listing(id="5", terms=["Spring 2027"], date_posted=1)]
    keep, dropped = simplify.select(rows)
    assert [x["id"] for x in keep] == ["5", "1"]
    assert dropped == {"inactive": 1, "other term": 1, "other category": 1}


def test_in_us():
    assert simplify.in_us(["Boston, MA"]) and simplify.in_us(["Remote in USA"])
    assert simplify.in_us(["NYC"]) and simplify.in_us(["SF", "Toronto, ON, Canada"])
    assert not simplify.in_us(["Toronto, ON, Canada"]) and not simplify.in_us(["London, UK"])


def test_simplify_sponsorship_field_skips(tmp_path):
    conn = init_db(tmp_path / "t.db")
    job = simplify.to_job(_listing(sponsorship="U.S. Citizenship is Required"),
                          "Summer 2027 software engineering intern. Python, SQL, React.")
    row = process(conn, job, KeywordMatcher(), Known())
    assert row["status"] == "skipped" and "citizenship" in row["skip_reason"].lower()


def test_simplify_fetch_limit_dedupe_and_non_us(tmp_path):
    rows = [_listing(id="1"), _listing(id="2", title="Data Engineer Intern"),
            _listing(id="3", title="ML Intern", locations=["Toronto, ON, Canada"]),
            _listing(id="4", title="Backend Intern")]
    known = Known()
    known.titles.add(title_key("Acme Photonics Inc", "Software Engineer Intern"))   # already seen elsewhere
    calls = []
    res = simplify.fetch(known, limit=1, listings=rows,
                         get_description=lambda u: (calls.append(u) or "desc", "test"))
    assert res.already_known == 1 and len(calls) == 1
    titles = {j.title: j for j in res.jobs}
    assert "Outside the US" in titles["ML Intern"].structured["title_only_skip"]
    assert "Data Engineer Intern" in titles and "Backend Intern" not in titles   # over the limit: next run


def test_never_fetches_linkedin_or_shorteners():
    assert not web.allowed_url("https://www.linkedin.com/jobs/view/1")
    assert not web.allowed_url("https://bit.ly/abc")
    assert not web.allowed_url("http://acme.com/jobs")
    assert web.allowed_url("https://jobs.lever.co/acme/1")


SEARCH_MD = """## HiringCafe job results (showing 2 of 9 matches)

### [Software Engineer Intern](https://hiringcafe.com/job/swe-intern-acme-x1?utm_source=claude)
**Acme Photonics**
- **Location:** Boston, Massachusetts, United States
- **Employment type:** Internship
- **Posted:** 2026-12-01
- **Job ID:** x1

Summary.

---

### [Data Analyst Intern](https://hiringcafe.com/job/da-intern-beta-x2?utm_source=claude)
**Beta Labs**
- **Posted:** 2026-11-01
- **Job ID:** x2
"""

DETAIL_MD = """# [Software Engineer Intern](https://hiringcafe.com/job/swe-intern-acme-x1?utm_source=claude)
**Acme Photonics**

- **Security clearance:** Secret
- **Job ID:** x1

## Full description
Summer 2027 internship. Python and SQL.
"""


class FakeClient:
    def __init__(self):
        self.calls = []

    def start(self):
        pass

    def call(self, tool, args):
        self.calls.append((tool, args))
        return SEARCH_MD if tool == "search_jobs" else DETAIL_MD


def test_hiringcafe_parse_search_strips_tracking():
    hits = hiringcafe.parse_search(SEARCH_MD)
    assert [h["id"] for h in hits] == ["x1", "x2"]
    assert hits[0]["url"] == "https://hiringcafe.com/job/swe-intern-acme-x1"
    assert hits[0]["company"] == "Acme Photonics" and hits[1]["company"] == "Beta Labs"


def test_hiringcafe_fetch_uses_filters_and_skips_clearance():
    fc = FakeClient()
    res = hiringcafe.fetch(Known(), limit=5, client=fc)
    search_args = [a for t, a in fc.calls if t == "search_jobs"][0]
    assert search_args["employment_types"] == ["Internship"]
    assert search_args["benefits_and_perks"] == ["visa_sponsorship"]
    assert search_args["security_clearances"] == ["None"] and search_args["location"] == "United States"
    assert {t for t, _ in fc.calls} == {"search_jobs", "get_job_details"}
    job = next(j for j in res.jobs if j.external_id == "x1")
    assert "security clearance" in job.structured["title_only_skip"]
    assert "Python and SQL" in job.description


def test_grad_only_titles_are_skipped():
    from tailorbird.filters import check_eligibility
    for t in ("PhD Intern - AI Research", "System Data Scientist Co-op (MS or PhD)",
              "Quant Trading Internship - Master's: Summer 2027"):
        assert check_eligibility(t, "Python").skip_reason == "Requires a Master's or PhD", t
    for t in ("Software Engineer Intern (BS/MS)", "Data Science Intern - Bachelor's or Master's",
              "Software Engineering Intern"):
        assert check_eligibility(t, "Python").keep, t


def test_masters_rule_handles_curly_apostrophe():
    from tailorbird.filters import check_eligibility
    r = check_eligibility("Data Scientist Co-op", "Currently pursuing a Master’s or PhD degree in Computer Science")
    assert r.skip_reason == "Requires a Master's or PhD"


def test_robots_txt_is_respected(monkeypatch):
    import urllib.robotparser
    from tailorbird.sources import web
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(["User-agent: *", "Disallow: /private/"])
    monkeypatch.setitem(web._ROBOTS, "https://jobs.example.com", rp)
    assert web.robots_allowed("https://jobs.example.com/careers/1")
    assert not web.robots_allowed("https://jobs.example.com/private/1")
    with pytest.raises(web.FetchError, match="robots.txt"):
        web.http_get("https://jobs.example.com/private/1")
