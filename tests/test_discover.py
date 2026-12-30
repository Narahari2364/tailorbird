import sys
import types

import pytest

import tailorbird.discover as discover
from tailorbird.db import init_db
from tailorbird.models import RawJob, SourceError, SourceResult


def _job(n):
    return RawJob(source="fake", company=f"Co{n}", title="Software Engineer Intern - Summer 2027",
                  url=f"https://x/{n}", external_id=str(n), description="Python")


@pytest.fixture
def fake_env(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    monkeypatch.setattr(discover, "init_db", lambda: init_db(db))
    monkeypatch.setattr(discover, "backup_db", lambda *a, **k: None)     # never touch the real data/backups
    monkeypatch.setattr(discover, "write_daily", lambda *a, **k: tmp_path / "r.md")
    monkeypatch.setattr(discover, "write_learn_queue", lambda *a, **k: (tmp_path / "l.md", []))
    monkeypatch.setattr(discover, "save_run", lambda *a, **k: None)
    monkeypatch.setattr(discover, "load_runs", lambda *a, **k: [])
    return db


def test_jobs_emitted_before_a_crash_are_kept(fake_env, monkeypatch):
    mod = types.ModuleType("fake_source")

    def fetch(known, limit, full_scan=False, emit=None, update=None):
        emit(_job(1))
        emit(_job(2))
        raise RuntimeError("net::ERR_TIMED_OUT")

    mod.fetch = fetch
    monkeypatch.setitem(sys.modules, "fake_source", mod)
    monkeypatch.setitem(discover.SOURCES, "fake", "fake_source")
    assert discover.run(["fake"], 10) == 1          # source failed...
    conn = init_db(fake_env)
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2   # ...but its jobs were saved
