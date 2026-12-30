"""Review app: login required, New matches by day, mark applied / not interested / drop, history, add a job."""

import json

import pytest
from fastapi.testclient import TestClient

from tailorbird import review_app
from tailorbird.db import init_db


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    review_app._cfg.update(password="correct horse battery", secret=b"s" * 32, db_path=db)
    monkeypatch.setattr(review_app, "start_tailoring", lambda job_id: None)
    monkeypatch.setattr(review_app, "attention", lambda c: [])
    c = init_db(db)
    for jid, ats, status, app_status in [(1, "greenhouse", "tailored", "tailored"),
                                         (2, "workday", "tailored", "tailored"),
                                         (3, "greenhouse", "tailored", "tailored")]:
        c.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ats, status, match_projected, "
                  "true_gaps) VALUES (?, 'simplify', ?, 'Acme Photonics', ?, ?, ?, ?, 91.0, '[\"Go\"]')",
                  (jid, str(jid), f"Software Engineer Intern {jid}", f"https://x/{jid}", ats, status))
        c.execute("INSERT INTO applications (job_id, status, resume_path) VALUES (?, ?, ?)", (jid, app_status, None))
    c.commit()
    tc = TestClient(review_app.app)
    return tc, db


def login(tc):
    r = tc.post("/login", data={"password": "correct horse battery"}, follow_redirects=False)
    assert r.status_code == 303 and "tb_session" in r.cookies


def test_everything_needs_login(client):
    tc, _ = client
    assert tc.get("/", follow_redirects=False).headers["location"] == "/login"
    assert tc.get("/file?p=resumes/x.pdf", follow_redirects=False).status_code == 303
    r = tc.post("/login", data={"password": "nope"}, follow_redirects=False)
    assert "tb_session" not in r.cookies


def test_files_only_from_allowed_folders(client):
    tc, _ = client
    login(tc)
    assert tc.get("/file?p=profile/answers.json").status_code == 404
    assert tc.get("/file?p=../../etc/passwd").status_code == 404
    assert tc.get("/file?p=.env").status_code == 404


def test_add_job_runs_filters_and_never_marks_linkedin_fetchable(client):
    tc, db = client
    login(tc)
    desc = "Summer 2027 software engineering internship. Python, SQL, React, Docker, AWS, PostgreSQL."
    tc.post("/add", data={"url": "https://www.linkedin.com/jobs/view/123", "company": "Beta Labs",
                          "title": "Software Engineering Intern", "description": desc, "term": "2027 - Summer"})
    tc.post("/add", data={"url": "https://jobs.lever.co/beta/1", "company": "Gamma Co",
                          "title": "Software Intern", "description": desc + " US citizenship required."})
    c = init_db(db)
    li = c.execute("SELECT * FROM jobs WHERE company='Beta Labs'").fetchone()
    assert li["status"] == "new" and li["ats"] == "linkedin_only" and li["source"] == "manual"
    assert c.execute("SELECT status FROM jobs WHERE company='Gamma Co'").fetchone()[0] == "skipped"


def _set(db, jid, status, app_status, resume="resumes/x.pdf", notes=None, **cols):
    c = init_db(db)
    c.execute("UPDATE jobs SET status=? WHERE id=?", (status, jid))
    for k, v in cols.items():
        c.execute(f"UPDATE jobs SET {k}=? WHERE id=?", (v, jid))
    stamp = "2026-12-24T10:00:00" if app_status == "applied" else None
    c.execute("UPDATE applications SET status=?, resume_path=?, notes=?, applied_at=? WHERE job_id=?",
              (app_status, resume, json.dumps(notes or {}), stamp, jid))
    c.commit()
    return c


def test_home_is_a_simple_list_newest_first_and_details_on_the_job_page(client):
    tc, db = client
    login(tc)
    _set(db, 2, "tailored", "tailored", notes={"tailored_at": "2026-12-24T09:00:00"}, location="Boston, MA",
         deadline="2027-01-15", eligibility_status="review",
         review_flags=json.dumps(["Export control: license possible"]))
    _set(db, 3, "tailored", "tailored", notes={"tailored_at": "2026-12-23T09:00:00"})
    _set(db, 1, "applied", "applied")
    body = tc.get("/").text
    assert "Strong matches (2)" in body and "Applied (1)" in body
    for want in ("Acme Photonics: Software Engineer Intern 2", "Job posting", "Download resume", "Mark as applied",
                 "SimplifyJobs"):
        assert want in body, want
    for gone in ("Approve", "Submit approved now", "Open filled form", "Ready to review", "prefill"):
        assert gone not in body, gone
    detail = tc.get("/job/2").text                    # tap the role: the details and "Not interested"
    for want in ("Boston, MA", "2027-01-15", "match 91%", "True gaps: Go", "Export control: license possible",
                 "Not interested"):
        assert want in detail, want


def test_mark_as_applied_and_not_interested(client):
    tc, db = client
    login(tc)
    _set(db, 2, "tailored", "tailored")
    c = _set(db, 3, "tailored", "tailored")
    tc.post("/job/2/applied")
    assert c.execute("SELECT status FROM jobs WHERE id=2").fetchone()[0] == "applied"
    assert c.execute("SELECT status FROM applications WHERE job_id=2").fetchone()[0] == "applied"
    tc.post("/job/3/not-interested")
    row = c.execute("SELECT status, skip_reason FROM jobs WHERE id=3").fetchone()
    assert row[0] == "skipped" and row[1].startswith("Owner: not interested")
    body = tc.get("/").text
    assert "Strong matches (0)" in body and "Applied (1)" in body


def test_submit_and_fill_routes_are_gone(client):
    tc, db = client
    login(tc)
    for path in ("/job/1/approve", "/submit-approved", "/job/1/open-form", "/job/1/answers", "/job/1/changes"):
        assert tc.post(path).status_code in (404, 405), path
    assert init_db(db).execute("SELECT applied_at FROM applications WHERE job_id=1").fetchone()[0] is None



def test_local_days_utc_created_at_and_local_applied_at():
    from datetime import date
    assert review_app.local_day("2026-12-25 01:36:19", utc=True) == date(2026, 12, 24)    # 8:36 PM in Boston
    assert review_app.local_day("2026-12-23T23:50:00") == date(2026, 12, 23)              # already local
    assert review_app.day_label(date(2026, 12, 24)) == "Thursday, Dec 24, 2026"


def test_home_groups_by_day_with_summary_and_history_page(client):
    tc, db = client
    login(tc)
    c = _set(db, 2, "tailored", "tailored", notes={"tailored_at": "2026-12-24T09:00:00"})
    c.execute("UPDATE jobs SET created_at='2026-12-24 15:00:00' WHERE id=2")              # Dec 24 in Boston
    c.execute("UPDATE jobs SET created_at='2026-12-23 15:00:00' WHERE id=3")
    c.commit()
    _set(db, 3, "tailored", "tailored", notes={"tailored_at": "2026-12-23T09:00:00"})
    _set(db, 1, "applied", "applied")                                                 # applied_at Dec 24, 10:00
    from datetime import date
    review_app.today_local = lambda: date(2026, 12, 24)
    try:
        body = tc.get("/").text
        assert "Applied today: <b>1</b>" in body and "this week: <b>1</b>" in body and "total: <b>1</b>" in body
        assert "Thursday, Dec 24, 2026: 1 new role<" in body and "Wednesday, Dec 23, 2026: 1 new role<" in body
        assert body.index("Thursday, Dec 24, 2026: 1 new role") < body.index("Wednesday, Dec 23, 2026: 1 new role")
        assert "Thursday, Dec 24, 2026: 1 applied" in body
        tc.post("/job/3/not-interested")
        rows = {r["day"]: r for r in review_app.history(init_db(db), today=review_app.targets.today())}
        assert sum(r["not_interested"] for r in rows.values()) == 1
        h = tc.get("/history").text
        assert "Last 30 days" in h and "Not interested" in h and "New roles" in h
    finally:
        review_app.today_local = lambda: review_app.datetime.now(review_app.LOCAL_TZ).date()


def test_best_match_first_within_each_day_with_source_labels(client):
    tc, db = client
    login(tc)
    c = _set(db, 2, "tailored", "tailored", source="boards", match_projected=85.0)
    _set(db, 3, "tailored", "tailored", match_projected=99.0)
    c.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ats, status, match_projected) VALUES "
              "(5, 'manual', 'm5', 'Hooli', 'ML Intern', 'https://m/5', 'other', 'tailored', 90.0)")
    c.execute("INSERT INTO applications (job_id, status, resume_path) VALUES (5, 'tailored', 'resumes/z.pdf')")
    c.execute("UPDATE jobs SET created_at='2026-12-24 15:00:00'")
    c.commit()
    body = tc.get("/").text
    assert body.index("Software Engineer Intern 3") < body.index("Software Engineer Intern 2")   # same title, better match
    for label in ("Added by me", "Company board", "SimplifyJobs"):
        assert label in body, label


def test_resume_downloads_under_its_real_file_name(client, monkeypatch, tmp_path):
    tc, db = client
    login(tc)
    root = tmp_path / "proj"
    (root / "resumes").mkdir(parents=True)
    pdf = root / "resumes" / "Jordan_Lee_Software_Engineer_Intern_Acme_Photonics_123456.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    monkeypatch.setattr(review_app, "PROJECT_ROOT", root)
    c = init_db(db)
    c.execute("UPDATE applications SET resume_path = ? WHERE job_id = 3", (str(pdf),))
    c.commit()
    home = tc.get("/").text
    assert f'download="{pdf.name}"' in home
    r = tc.get("/file?p=resumes/" + pdf.name)
    assert r.status_code == 200 and pdf.name in r.headers["content-disposition"]


def test_drop_removes_a_closed_role_and_counts_in_history(client):
    tc, db = client
    login(tc)
    c = init_db(db)
    c.execute("UPDATE applications SET resume_path = 'resumes/x.pdf' WHERE job_id = 3")
    c.commit()
    assert 'action="/job/3/drop"' in tc.get("/").text
    r = tc.post("/job/3/drop", follow_redirects=False)
    assert r.status_code == 303
    row = init_db(db).execute("SELECT status, skip_reason, skipped_at FROM jobs WHERE id = 3").fetchone()
    assert row[0] == "skipped" and row[1].startswith("Owner: dropped") and row[2]
    assert 'action="/job/3/drop"' not in tc.get("/").text
    hist = review_app.history(init_db(db))
    assert sum(d["dropped"] for d in hist) == 1 and sum(d["not_interested"] for d in hist) == 0


def test_today_count_and_good_matches_below_strong(client):
    from datetime import datetime
    tc, db = client
    login(tc)
    c = init_db(db)
    now = review_app.targets.now().isoformat(timespec="seconds")
    c.execute("UPDATE applications SET resume_path = 'resumes/x.pdf', notes = ? WHERE job_id IN (2, 3)",
              (json.dumps({"tailored_at": now}),))
    c.execute("UPDATE jobs SET match_tier = 'good' WHERE id = 3")
    c.commit()
    home = tc.get("/").text
    assert "Today: 2 of 30 ready" in home
    assert home.index("Strong matches (1)") < home.index("Good matches (1)")
    assert home.count("Good match</span>") == 1


def test_new_matches_grouped_by_day_added_not_day_found_and_show_posted_date(client):
    tc, db = client
    login(tc)
    # found Dec 17, posted Dec 18, resume made (added to the list) Dec 25
    c = _set(db, 2, "tailored", "tailored", notes={"tailored_at": "2026-12-25T17:27:00",
                                                   "rebuilt_at": "2026-12-26T00:30:00"})
    c.execute("UPDATE jobs SET created_at='2026-12-17 15:00:00', posted_date='2026-12-18' WHERE id=2")
    c.commit()
    body = tc.get("/").text
    assert "Friday, Dec 25, 2026: 1 new role<" in body and "Dec 17, 2026" not in body
    assert "Saturday, Dec 26" not in body                       # a later rebuild doesn't move it
    assert "Posted Dec 18" in body
    from datetime import date
    rows = {r["day"]: r for r in review_app.history(init_db(db), today=date(2026, 12, 26))}
    assert rows[date(2026, 12, 25)]["found"] == 1 and rows[date(2026, 12, 17)]["found"] == 0


def test_rebuild_keeps_the_day_the_resume_was_first_made():
    import inspect
    from tailorbird import tailor
    assert "keep_tailored_at" in inspect.signature(tailor.build).parameters
    assert "keep_tailored_at=True" in inspect.getsource(tailor.rebuild)
