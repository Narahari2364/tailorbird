"""Rendering missing descriptions: re-filters with the new text, never opens blocked links."""

import json

from tailorbird import render
from tailorbird.db import init_db


def _add(conn, ext, url, title="Software Engineer Intern"):
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, status, description, structured_json) "
                 "VALUES ('simplify', ?, 'Acme Photonics', ?, ?, 'new', '', ?)",
                 (ext, title, url, json.dumps({"work_term": "2027 - Summer", "job_type": "Internship"})))
    conn.commit()


def test_render_fills_description_and_reruns_filters(tmp_path):
    conn = init_db(tmp_path / "t.db")
    _add(conn, "a", "https://acme.example/jobs/1")
    _add(conn, "b", "https://acme.example/jobs/2", title="Backend Intern")
    _add(conn, "c", "https://www.linkedin.com/jobs/view/3")
    _add(conn, "d", "https://acme.example/jobs/4", title="Data Intern")
    pages = {
        "https://acme.example/jobs/1": "Summer 2027 software internship. Python, SQL, React, Docker, AWS. " * 10,
        "https://acme.example/jobs/2": "Summer 2027 internship. Requires an active security clearance. Python. " * 10,
        "https://acme.example/jobs/4": "Loading...",
    }
    opened = []
    stats = render.run(conn=conn, render=lambda u: opened.append(u) or pages[u])
    assert "https://www.linkedin.com/jobs/view/3" not in opened
    assert stats == {"rendered": 2, "still_empty": 1, "kept": 1, "skipped": 1, "blocked": 1}
    rows = {r["external_id"]: r for r in conn.execute("SELECT * FROM jobs")}
    assert rows["a"]["status"] == "new" and rows["a"]["keyword_count"] >= 5
    assert json.loads(rows["a"]["structured_json"])["description_from"] == "rendered page"
    assert rows["b"]["status"] == "skipped" and "clearance" in rows["b"]["skip_reason"].lower()
    assert rows["d"]["description"] == ""          # left for a later try


def test_clean_text_drops_buttons_and_cookie_lines():
    assert render.clean_text("Apply now\nAccept all cookies\nWe build things.\n\n\n\nShare") == "We build things."
