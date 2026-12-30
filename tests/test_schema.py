import sqlite3

import pytest

from tailorbird.db import init_db


@pytest.fixture
def conn(tmp_path):
    c = init_db(tmp_path / "test.db")
    yield c
    c.close()


def add_job(conn, **kw):
    row = {"source": "boards", "company": "Acme", "title": "SWE Intern",
           "url": "https://example.com/1", **kw}
    cols = ", ".join(row)
    qs = ", ".join("?" * len(row))
    return conn.execute(f"INSERT INTO jobs ({cols}) VALUES ({qs})", list(row.values())).lastrowid


def test_tables_exist(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "applications"} <= names


def test_job_defaults_to_new(conn):
    jid = add_job(conn)
    assert conn.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()[0] == "new"


def test_invalid_status_rejected(conn):
    for bad in ("submitted", "approved", "prefilled"):
        with pytest.raises(sqlite3.IntegrityError):
            add_job(conn, status=bad)


def test_applications_have_no_submit_or_approval_columns(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
    assert cols == {"id", "job_id", "resume_path", "status", "applied_at", "notes"}
    jid = add_job(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO applications (job_id, status) VALUES (?, 'submitted')", (jid,))


def test_backup_db_keeps_newest_14(tmp_path):
    from tailorbird.db import backup_db, backup_dir, init_db
    db = tmp_path / "tailorbird.db"
    assert backup_db("x", db) is None                     # no database yet: nothing to copy
    conn = init_db(db)
    conn.execute("INSERT INTO jobs (source, company, title, url, status) VALUES ('boards','Acme','T','u','new')")
    conn.commit()
    conn.close()
    paths = [backup_db("daily run", db) for _ in range(16)]
    kept = sorted(backup_dir(db).glob("tailorbird_*.db"))
    assert len(kept) == 14 and kept[-1] == paths[-1] and paths[0] not in kept
    assert paths[-1].name.endswith("_daily-run.db")
    import sqlite3
    assert sqlite3.connect(paths[-1]).execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def test_newer_database_version_is_refused(tmp_path):
    from tailorbird.db import init_db
    db = tmp_path / "tailorbird.db"
    conn = init_db(db)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError):
        init_db(db)
