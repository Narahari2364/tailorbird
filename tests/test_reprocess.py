import json

from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.reprocess import reprocess


def _insert(conn, **kw):
    row = {"source": "boards", "company": "Acme", "title": "Software Engineer Intern", "url": "https://x/1",
           "external_id": "1", "description": "Python, SQL", "status": "new", "eligibility_status": "eligible",
           "structured_json": json.dumps({"work_term": "2027 - Summer"}), **kw}
    conn.execute(f"INSERT INTO jobs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.commit()


def test_reprocess_rechecks_eligibility_text(tmp_path):
    conn = init_db(tmp_path / "t.db")
    _insert(conn, description="Python. Penultimate year of study (2028 graduate).")
    reprocess(conn, KeywordMatcher(skills={"can_defend": ["Python"], "learning": []}))
    row = conn.execute("SELECT status, skip_reason FROM jobs").fetchone()
    assert row["status"] == "skipped" and row["skip_reason"].startswith("Graduation")


def test_reprocess_recomputes_match_for_open_jobs(tmp_path):
    conn = init_db(tmp_path / "t.db")
    _insert(conn)
    reprocess(conn, KeywordMatcher(skills={"can_defend": ["Python"], "learning": []}))
    row = conn.execute("SELECT eligibility_status, match_projected FROM jobs").fetchone()
    assert row["eligibility_status"] == "eligible" and row["match_projected"] == 50.0


def test_reprocess_requeues_target_skips_that_now_fit(tmp_path):
    conn = init_db(tmp_path / "t.db")
    _insert(conn, title="Security Engineer Intern", status="skipped", eligibility_status=None,
            skip_reason="Not software, data, AI/ML, or analytics")
    stats = reprocess(conn, KeywordMatcher(skills={"can_defend": [], "learning": []}))
    assert stats["requeued"] == 1 and conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_reprocess_leaves_source_and_owner_skips_alone(tmp_path):
    from tailorbird.db import init_db
    from tailorbird.keywords import KeywordMatcher
    from tailorbird.reprocess import reprocess
    conn = init_db(tmp_path / "t.db")
    for i, reason in enumerate(["Outside the US (London, UK)", "weak fit", "Source: not qualified (GPA)",
                                "Requires a security clearance (HiringCafe: Secret)"]):
        conn.execute("INSERT INTO jobs (source, external_id, company, title, url, description, status, skip_reason) "
                     "VALUES ('simplify', ?, 'Acme Photonics', 'Software Engineer Intern', ?, "
                     "'Summer 2027 internship. Python, SQL.', 'skipped', ?)", (str(i), f"https://x/{i}", reason))
    conn.commit()
    assert reprocess(conn, KeywordMatcher())["requeued"] == 0
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4
