"""Daily run: what gets tailored, notifications, launchd plists, re-judged automatic skips."""

import json

from tailorbird import daily, notify, reprocess
from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher


def _add(conn, ext, source="boards", title="Software Engineer Co-op", match=95.0, kw=10, ats="greenhouse", company="Acme",
         status="new", skip=None, flags=None):
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, ats, status, match_projected, "
                 "keyword_count, eligibility_status, description, skip_reason, review_flags) VALUES "
                 "(?, ?, ?, ?, ?, ?, ?, ?, ?, 'eligible', 'Python SQL', ?, ?)",
                 (source, ext, company, title, f"https://x/{ext}", ats, status, match, kw, skip, flags))
    conn.commit()
    return conn.execute("SELECT id FROM jobs WHERE external_id = ?", (ext,)).fetchone()[0]


def test_tailor_queue_best_first_up_to_30(tmp_path):
    conn = init_db(tmp_path / "t.db")
    n1 = _add(conn, "n1")
    g1 = _add(conn, "g1", source="simplify", ats="workday", match=99.0, kw=12)
    _add(conn, "n3", match=40.0)                                                 # fit below 80
    _add(conn, "g3", source="simplify", ats="lever", kw=3)                       # fewer than 6 matched keywords
    _add(conn, "h1", source="hiringcafe", title="Marketing Co-op")              # not software, data or AI
    _add(conn, "t1", status="tailored")                                          # already tailored
    assert daily.tailor_queue(conn) == [g1, n1]                                  # best first, any source
    n2 = _add(conn, "n2", match=85.0)                                            # a weaker match
    assert daily.tailor_queue(conn) == [g1, n1, n2]
    for i in range(35):
        _add(conn, f"m{i}", source="hiringcafe")
    assert len(daily.tailor_queue(conn)) == 30


def test_reprocess_rejudges_rule_auto_skips_but_not_owner_skips(tmp_path):
    conn = init_db(tmp_path / "t.db")
    good = _add(conn, "a", status="skipped", skip="Auto-skip: 5 matched keywords < 6")
    still_bad = _add(conn, "b", status="skipped", skip="Auto-skip: fit 40.0 < 80", match=40.0)
    owner = _add(conn, "c", status="skipped", skip="Owner: weak fit")
    source = _add(conn, "d", status="skipped", skip="Outside the US (London, UK)")

    stats = reprocess.reprocess(conn, KeywordMatcher())      # 'Python SQL' = 2 keywords: both still fail
    st = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    assert st[owner] == "skipped" and st[source] == "skipped"
    reasons = dict(conn.execute("SELECT id, skip_reason FROM jobs").fetchall())
    assert reasons[owner] == "Owner: weak fit"
    assert st[still_bad] == "skipped" and reasons[still_bad].startswith("Auto-skip: ")
    assert stats["auto_reopened"] == 2 and st[good] == "skipped"


def test_reopen_auto_skips_restores_tailored_status(tmp_path):
    conn = init_db(tmp_path / "t.db")
    j = _add(conn, "a", status="skipped", skip="Auto-skip: fit 70.0 < 80")
    conn.execute("INSERT INTO applications (job_id, status, resume_path) VALUES (?, 'tailored', '/r.pdf')", (j,))
    conn.commit()
    assert reprocess.reopen_auto_skips(conn) == 1
    assert tuple(conn.execute("SELECT status, skip_reason FROM jobs WHERE id = ?", (j,)).fetchone()) == ("tailored", None)


def test_push_sends_title_and_skips_without_topic():
    sent = []

    class R:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        sent.append((req.full_url, req.get_header("Title"), req.data.decode()))
        return R()
    assert notify.push("Application submitted", "Acme: SWE at 09:12", cfg={"NTFY_TOPIC": "abc"}, opener=opener)
    assert sent == [("https://ntfy.sh/abc", "Application submitted", "Acme: SWE at 09:12")]
    assert not notify.push("x", "y", cfg={}, opener=opener) and len(sent) == 1


def test_email_needs_all_settings_and_uses_ssl_login():
    calls = []

    class S:
        def __init__(self, host, port, context, timeout):
            calls.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            calls.append(("login", u, p))

        def send_message(self, m):
            calls.append(("send", m["To"], m["Subject"]))
    assert not notify.email("s", "b", cfg={"GMAIL_ADDRESS": "a@example.com"}, smtp=S)
    cfg = {"GMAIL_ADDRESS": "a@example.com", "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop", "DAILY_EMAIL_TO": "a@example.com"}
    assert notify.email("Subject", "Body", cfg=cfg, smtp=S)
    assert calls == [("smtp.gmail.com", 465), ("login", "a@example.com", "abcdefghijklmnop"),
                     ("send", "a@example.com", "Subject")]


def test_finish_pushes_new_matches_and_failures(tmp_path, monkeypatch):
    conn = init_db(tmp_path / "t.db")
    j = _add(conn, "a", status="tailored")
    conn.execute("INSERT INTO applications (job_id, status, resume_path, notes) VALUES (?, 'tailored', '/r.pdf', ?)",
                 (j, json.dumps({"tailored_at": "2026-12-24T09:10:00"})))
    k = _add(conn, "b", status="tailored")                                       # tailored on an earlier day
    conn.execute("INSERT INTO applications (job_id, status, resume_path, notes) VALUES (?, 'tailored', '/s.pdf', ?)",
                 (k, json.dumps({"tailored_at": "2026-12-20T09:10:00"})))
    conn.commit()
    pushes, mails = [], []
    monkeypatch.setattr(notify, "push", lambda t, m, **kw: pushes.append((t, m)) or True)
    monkeypatch.setattr(notify, "email", lambda s, b, **kw: mails.append((s, b)) or True)
    monkeypatch.setattr(daily, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(daily, "STATE_FILE", tmp_path / "state.json")
    run = daily.Run()
    run.steps = [{"step": "discover", "ok": False, "error": "RuntimeError: boom"}]
    assert daily.finish(conn, run, "2026-12-24T09:00:00", [j]) == 1
    titles = [t for t, _ in pushes]
    assert "1 new role ready." in titles
    assert "Tailorbird daily run had problems" in titles
    assert not any("applied" in t.lower() or "review" in t.lower() for t in titles)
    assert len(mails) == 1 and "1 new matched role" in mails[0][0]


def test_daily_plist_and_time_check():
    p = daily.daily_plist("08:30")
    assert p["StartCalendarInterval"] == [{"Hour": h, "Minute": 30} for h in (8, 11, 14, 17, 20)]
    assert p["RunAtLoad"]                                        # a run missed while the Mac was off is made up
    assert [x["Hour"] for x in daily.daily_plist("09:00")["StartCalendarInterval"]] == [9, 12, 15, 18, 21]
    assert p["ProgramArguments"][:2] == ["/usr/bin/caffeinate", "-i"] and p["ProgramArguments"][3:] == ["-m", "tailorbird.daily"] and ".local/bin" in p["EnvironmentVariables"]["PATH"]
    a = daily.app_plist()
    assert a["RunAtLoad"] and a["KeepAlive"] and a["ProgramArguments"][-1] == "tailorbird.review_app"
    import pytest
    with pytest.raises(ValueError):
        daily.daily_plist("25:00")


def test_cross_source_duplicates_keep_the_first_copy_and_hide_applied_roles(tmp_path):
    from tailorbird import dedupe
    conn = init_db(tmp_path / "t.db")
    groups = [dedupe.company_names("State of Example") | dedupe.company_names("ExDOT")]
    applied = _add(conn, "a", company="ExDOT (Example Department of Transportation)",
                   title="GIS AI Data Engineer Co-op Spring 2027", status="applied")
    first = _add(conn, "n", company="ExDOT (Example Department of Transportation)",
                 title="GIS Data Analyst Co-op Spring 2027", status="tailored")
    other = _add(conn, "s1", source="simplify", company="State of Example",
                 title="GIS Data Analyst Co-op", status="tailored")
    again = _add(conn, "s2", source="simplify", company="State of Example",
                 title="GIS AI Data Engineer Co-op", status="tailored")
    diff = _add(conn, "s3", source="simplify", company="Harbor Authority", title="Business & Data Analytics Intern")
    diff2 = _add(conn, "s4", source="simplify", company="Harbor Authority",
                 title="Summer Intern - Data Analytics & Business Intelligence")
    hidden = dict(dedupe.hide_duplicates(conn, groups))
    st = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    assert st[first] == "tailored" and st[other] == "skipped" and "on boards" in hidden[other]
    assert st[again] == "skipped" and "already applied" in hidden[again]
    assert st[diff] == "new" and st[diff2] == "new" and st[applied] == "applied"     # an extra word: different


def test_employer_and_title_matching_rules():
    from tailorbird import dedupe
    assert dedupe.related_employers("Acme Robotics, Inc.", "ACME Robotics", [])
    assert dedupe.related_employers("Example University, Office of the President", "Example University", [])
    assert not dedupe.related_employers("Acme", "Globex", [])
    assert dedupe.same_title("Software Engineer Co-op (Spring 2027)", "Software Engineer Intern")
    assert not dedupe.same_title("GIS Data Analyst Co-op", "GIS AI Data Engineer Co-op")


def _tailored(conn, ext, when, status="tailored", **kw):
    j = _add(conn, ext, status=status, **kw)
    conn.execute("INSERT INTO applications (job_id, status, resume_path, notes, applied_at) "
                 "VALUES (?, ?, '/r.pdf', ?, ?)",
                 (j, "applied" if status == "applied" else "tailored", json.dumps({"tailored_at": when}),
                  when if status == "applied" else None))
    conn.commit()
    return j


def test_decide_morning_reruns_and_stops(tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(daily, "PAUSE_FILE", tmp_path / "paused")
    at = lambda h, m=0: datetime(2026, 12, 26, h, m)
    morning = [{"mode": "morning", "started": "2026-12-26T09:00:00", "finished": "2026-12-26T09:40:00"}]
    assert daily.decide(at(7), [], 0)[0] == "skip"                 # start-up before 8:50 waits for 9:00
    assert daily.decide(at(9), [], 0)[0] == "morning"
    assert daily.decide(at(13), [], 0)[0] == "morning"             # Mac was off at 9: make the run up
    assert daily.decide(at(12), morning, 10)[0] == "rerun"         # under 25 ready
    assert daily.decide(at(12), morning, 25)[0] == "skip"          # target reached
    assert daily.decide(at(21), morning, 10)[0] == "rerun"
    assert daily.decide(at(22), morning, 10)[0] == "skip"          # no reruns after 9 PM
    (tmp_path / "paused").write_text("x")
    assert daily.decide(at(9), [], 0)[0] == "skip"


def test_ready_today_counts_todays_resumes_still_open_or_applied(tmp_path):
    conn = init_db(tmp_path / "t.db")
    _tailored(conn, "a", "2026-12-26T09:10:00")
    _tailored(conn, "b", "2026-12-26T12:10:00", status="applied")
    _tailored(conn, "c", "2026-12-26T12:20:00", status="skipped")    # dropped: made today, not ready
    _tailored(conn, "d", "2026-12-25T09:10:00")                      # yesterday
    assert daily.ready_today(conn, "2026-12-26") == 2
    assert daily.tailored_today(conn, "2026-12-26") == 3


def test_good_tier_fills_only_with_clean_70_to_79_and_survives_reprocess(tmp_path):
    from tailorbird import matches
    conn = init_db(tmp_path / "t.db")
    strong = _add(conn, "s", match=95.0)
    good = _add(conn, "g", match=75.0, status="skipped", skip="Auto-skip: fit 75.0 < 80")
    review = _add(conn, "r", match=75.0)
    conn.execute("UPDATE jobs SET eligibility_status = 'review' WHERE id = ?", (review,))
    low = _add(conn, "l", match=60.0)
    conn.commit()
    q = matches.good_queue(conn, 10)
    assert good in q and strong not in q and review not in q and low not in q
    matches.mark_good(conn, [good])
    assert conn.execute("SELECT status, match_tier FROM jobs WHERE id = ?", (good,)).fetchone()[:] == ("new", "good")
    assert good not in matches.tailor_queue(conn)                  # never mixed into the strong queue
    conn.execute("UPDATE jobs SET status = 'tailored' WHERE id = ?", (good,))
    conn.commit()
    matches.sweep(conn)                                            # judged by its own tier: stays
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (good,)).fetchone()[0] == "tailored"


def test_usage_limit_pauses_tailoring_without_failing(tmp_path, monkeypatch):
    from tailorbird import rewriter, tailor
    from tailorbird.keywords import KeywordMatcher
    conn = init_db(tmp_path / "t.db")
    a, b = _add(conn, "a"), _add(conn, "b")
    monkeypatch.setattr(tailor, "USAGE_PAUSE_FILE", tmp_path / "pause.json")
    calls = []

    def fake_auto(conn, job_id, *args, **kw):
        calls.append(job_id)
        raise rewriter.UsageLimitError("Claude usage limit reached: resets 3pm")
    monkeypatch.setattr(tailor, "auto", fake_auto)
    rows, _ = tailor.run_top(conn, 0, None, KeywordMatcher(), job_ids=[a, b], reports_dir=tmp_path)
    assert calls == [a]                                            # stops at the first limit hit
    assert all(r["error"].startswith("WAITING") for r in rows)
    assert json.loads((tmp_path / "pause.json").read_text())["waiting"] == [a, b]
    st = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    assert st[a] == "new" and st[b] == "new"                       # both stay open for a later run
    assert rewriter.is_usage_limit("You've hit your limit · resets 3pm")
    assert not rewriter.is_usage_limit("Not logged in · Please run /login")


def test_dropped_connection_is_retried(monkeypatch):
    from tailorbird.sources import web
    calls = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def fake_open(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionResetError("reset by peer")
        return Resp()
    monkeypatch.setattr(web.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(web, "RETRY_WAIT", 0)
    monkeypatch.setattr(web, "robots_allowed", lambda url: True)
    assert web.http_get("https://raw.githubusercontent.com/x") == b"ok" and len(calls) == 2
