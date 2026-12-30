"""Company job boards source (Greenhouse, Lever, Ashby public APIs)."""

import json

from tailorbird.db import init_db
from tailorbird.models import Known
from tailorbird.sources import boards


def test_board_from_url():
    assert boards.board_from_url("https://boards.greenhouse.io/acmephotonics/jobs/123") == ("greenhouse", "acmephotonics")
    assert boards.board_from_url("https://job-boards.greenhouse.io/embed/job_app?for=acme&token=9") == ("greenhouse", "acme")
    assert boards.board_from_url("https://jobs.lever.co/acme/abc-123") == ("lever", "acme")
    assert boards.board_from_url("https://jobs.ashbyhq.com/acme/uuid") == ("ashby", "acme")
    assert boards.board_from_url("https://acme.wd1.myworkdayjobs.com/x") is None


def test_only_us_internships_in_target_years_are_read():
    assert boards.wanted("Software Engineer Intern", "Boston, MA") is None
    assert boards.wanted("Data Co-op (Spring 2027)", None) is None
    assert boards.wanted("Senior Software Engineer", "Boston, MA") == "not an internship or co-op"
    assert boards.wanted("Software Engineer Intern, Fall 2027", "Boston, MA") == "other term in the title"
    assert boards.wanted("Summer 2026 Intern", "NYC") == "other term in the title"
    assert boards.wanted("Software Engineer Intern", "London, United Kingdom") == "outside the US"
    assert boards.wanted("Software Engineering Intern 2027 (Dublin)", "Dublin, IE") == "outside the US"
    assert boards.wanted("Machine Learning Intern 2027 (Zurich)", "Zurich, CH") == "outside the US"
    assert boards.wanted("2027 Summer Software Engineer Intern, Dublin", "Dublin") == "outside the US"
    assert boards.wanted("Software Engineer Intern", "Dublin, OH") is None          # a US Dublin
    assert boards.wanted("Software Engineer Intern", "San Francisco, CA") is None


def test_fetch_reads_new_postings_from_each_ats_and_skips_known(tmp_path, monkeypatch):
    monkeypatch.setattr(boards, "boards", lambda: [{"name": "Acme Photonics", "ats": "greenhouse", "board": "acme"},
                                                   {"name": "Beta Labs", "ats": "lever", "board": "beta"},
                                                   {"name": "Gamma AI", "ats": "ashby", "board": "gamma"}])
    monkeypatch.setattr(boards, "auto_add", lambda conn: 0)
    pages = {
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs": {"jobs": [
            {"id": 1, "title": "2027 Summer Software Engineer Intern", "location": {"name": "Boston, MA"},
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/1"},
            {"id": 2, "title": "Staff Engineer", "location": {"name": "Boston, MA"}, "absolute_url": "u2"},
            {"id": 3, "title": "Data Intern", "location": {"name": "Boston, MA"}, "absolute_url": "known-url"}]},
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1": {"content": "&lt;p&gt;Python and SQL&lt;/p&gt;"},
        "https://api.lever.co/v0/postings/beta?mode=json": [
            {"id": "b1", "text": "Data Engineering Co-op", "categories": {"location": "New York, NY"},
             "hostedUrl": "https://jobs.lever.co/beta/b1", "createdAt": 1798000000000, "descriptionPlain": "Spark"}],
        "https://api.ashbyhq.com/posting-api/job-board/gamma": {"jobs": [
            {"id": "g1", "title": "ML Intern (Spring 2027)", "location": "Remote, US",
             "jobUrl": "https://jobs.ashbyhq.com/gamma/g1", "descriptionPlain": "PyTorch"}]},
    }
    known = Known(urls={"known-url"})
    res = boards.fetch(known, conn=init_db(tmp_path / "t.db"), get_json=lambda u: pages[u])
    got = {j.title: j for j in res.jobs}
    assert set(got) == {"2027 Summer Software Engineer Intern", "Data Engineering Co-op", "ML Intern (Spring 2027)"}
    assert "Python and SQL" in got["2027 Summer Software Engineer Intern"].description
    assert got["2027 Summer Software Engineer Intern"].structured["work_term"] == "2027 - Summer"
    assert got["ML Intern (Spring 2027)"].structured["work_term"] == "2027 - Spring"
    assert got["Data Engineering Co-op"].structured["job_type"] == "Co-op"
    assert got["Data Engineering Co-op"].external_id == "lever:beta:b1" and res.already_known == 1


def test_boards_seen_in_other_sources_are_added_automatically(tmp_path, monkeypatch):
    monkeypatch.setattr(boards, "AUTO_PATH", tmp_path / "auto.json")
    monkeypatch.setattr(boards, "SEED_PATH", tmp_path / "seed.json")
    (tmp_path / "seed.json").write_text(json.dumps({"companies": [{"name": "Acme", "ats": "lever", "board": "acme"}]}))
    conn = init_db(tmp_path / "t.db")
    for i, (url, ats) in enumerate([("https://jobs.lever.co/acme/1", "lever"),          # already seeded
                                    ("https://boards.greenhouse.io/beta/jobs/2", "greenhouse"),
                                    ("https://jobs.ashbyhq.com/gamma/3", "ashby")]):
        conn.execute("INSERT INTO jobs (source, external_id, company, title, url, ats, status) "
                     "VALUES ('simplify', ?, 'Co', 'Intern', ?, ?, 'new')", (str(i), url, ats))
    conn.commit()
    assert boards.auto_add(conn) == 2 and boards.auto_add(conn) == 0
    assert {(c["ats"], c["board"]) for c in boards.boards()} == {("lever", "acme"), ("greenhouse", "beta"), ("ashby", "gamma")}


def test_workday_boards_search_interns_and_keep_us_sites_only(tmp_path, monkeypatch):
    entry = {"name": "Acme Photonics", "ats": "workday", "board": "acme|wd5|AcmeCareers"}
    monkeypatch.setattr(boards, "boards", lambda: [entry])
    monkeypatch.setattr(boards, "auto_add", lambda conn: 0)
    host = "https://acme.wd5.myworkdayjobs.com"
    calls = []

    def get_json(url, data=None, headers=None):
        calls.append((url, data))
        if url.endswith("/jobs"):
            return {"total": 3, "jobPostings": [
                {"title": "Software Engineer Intern - Summer 2027", "externalPath": "/job/US-MA-Boston/SWE-Intern_R1",
                 "locationsText": "2 Locations", "postedOn": "Posted Today"},
                {"title": "Data Intern", "externalPath": "/job/China-Shanghai/Data-Intern_R2",
                 "locationsText": "China, Shanghai", "postedOn": "Posted 3 Days Ago"},
                {"title": "ML Intern", "externalPath": "/job/San-Jose/ML-Intern_R3", "locationsText": "San Jose",
                 "postedOn": "Posted 30+ Days Ago"}]}
        return {"jobPostingInfo": {"jobDescription": "<p>Python, SQL</p>"}}
    res = boards.fetch(Known(), conn=init_db(tmp_path / "t.db"), get_json=get_json)
    got = {j.title: j for j in res.jobs}
    assert set(got) == {"Software Engineer Intern - Summer 2027", "ML Intern"}          # Shanghai left out
    assert got["ML Intern"].url == host + "/AcmeCareers/job/San-Jose/ML-Intern_R3"
    assert "Python, SQL" in got["ML Intern"].description
    assert b'"searchText": "intern"' in calls[0][1]
    assert boards.board_from_url(host + "/en-US/AcmeCareers/job/US-MA-Boston/SWE_R1") == ("workday", "acme|wd5|AcmeCareers")


def test_smartrecruiters_api_is_not_called():
    from urllib.parse import urlparse
    from tailorbird.sources import web
    assert web._smartrecruiters(urlparse("https://jobs.smartrecruiters.com/Acme/123-intern")) is None
