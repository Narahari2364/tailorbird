import json
from datetime import date

import pytest

from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher
from tailorbird.models import RawJob, SourceResult
from tailorbird.pipeline import load_known, process, ranked
from tailorbird.report import write_daily, write_learn_queue

SKILLS = {"can_defend": ["Python", "SQL", "AWS"], "learning": ["Kubernetes"]}


@pytest.fixture
def env(tmp_path):
    conn = init_db(tmp_path / "t.db")
    yield conn, KeywordMatcher(skills=SKILLS), tmp_path
    conn.close()


def job(n, title="Software Engineer Intern - Summer 2027", desc="Python, SQL, AWS, Kubernetes, Terraform",
        posted="2026-12-10"):
    return RawJob(source="boards", company=f"Co{n}", title=title, url=f"https://x/{n}",
                  external_id=str(n), posted_date=posted, description=desc)


def test_kept_job_scored(env):
    conn, m, _ = env
    row = process(conn, job(1), m, load_known(conn))
    assert row["status"] == "new"
    assert (row["match_can_defend"], row["match_learning"], row["match_projected"]) == (60.0, 20.0, 80.0)
    assert json.loads(row["true_gaps"]) == ["Terraform"]


def test_duplicates_ignored(env):
    conn, m, _ = env
    known = load_known(conn)
    assert process(conn, job(1), m, known) is not None
    assert process(conn, job(1), m, known) is None
    assert process(conn, job(1), m, load_known(conn)) is None


def test_skips_recorded(env):
    conn, m, _ = env
    k = load_known(conn)
    a = process(conn, job(1, desc="Python. Must be a U.S. citizen."), m, k)
    b = process(conn, job(2, title="Senior Software Engineer"), m, k)
    assert a["status"] == b["status"] == "skipped"
    assert "citizenship" in a["skip_reason"].lower() and "internship" in b["skip_reason"].lower()


def test_ranking(env):
    conn, m, _ = env
    k = load_known(conn)
    process(conn, job(1, desc="Terraform, Python", posted="2026-12-12"), m, k)   # 50%
    process(conn, job(2, desc="Python, SQL", posted="2026-12-01"), m, k)         # 100%, older
    process(conn, job(3, desc="Python, AWS", posted="2026-12-05"), m, k)         # 100%, newer
    assert [r["company"] for r in ranked(conn)] == ["Co3", "Co2", "Co1"]


def test_reports(env):
    conn, m, tmp = env
    k = load_known(conn)
    rows = [process(conn, job(i), m, k) for i in range(4)]
    rows.append(process(conn, job(9, desc="Secret clearance required"), m, k))
    res = SourceResult("boards", seen=5)
    p = write_daily(conn, [res], rows, reports_dir=tmp, today=date(2026, 12, 17))
    text = p.read_text()
    assert p.name == "2026-12-17.md"
    assert "Requires security clearance" in text and "Top 25" in text and "Terraform" in text
    lq, top = write_learn_queue(conn, reports_dir=tmp)
    assert top == [("Terraform", 4)]
    assert "| Terraform | 4 |" in lq.read_text()


def test_low_keyword_jobs_rank_after_well_described_ones(env):
    conn, m, _ = env
    k = load_known(conn)
    process(conn, job(1, desc="Python", posted="2026-12-15"), m, k)                        # 1 keyword, 100%
    process(conn, job(2, desc="Python, SQL, AWS, Terraform, Docker, Go, Rust"), m, k)       # 7 keywords, ~43%
    order = [r["company"] for r in ranked(conn)]
    assert order == ["Co2", "Co1"]
    low = conn.execute("SELECT review_flags, keyword_count FROM jobs WHERE company='Co1'").fetchone()
    assert low["keyword_count"] == 1 and "unreliable" in low["review_flags"]



def test_apply_soon_and_term_columns(env):
    import json as _json
    from datetime import date as _date, timedelta
    conn, m, tmp = env
    k = load_known(conn)
    today = _date(2026, 12, 17)
    soon = job(1)
    soon.deadline = (today + timedelta(days=3)).isoformat()
    soon.structured = {"work_term": "2027 - Summer"}
    later = job(2)
    later.deadline = (today + timedelta(days=30)).isoformat()
    rows = [process(conn, soon, m, k), process(conn, later, m, k)]
    text = write_daily(conn, [SourceResult("boards")], rows, reports_dir=tmp, today=today).read_text()
    apply_soon = text.split("## Apply soon")[1].split("\n## ")[0]
    assert "Co1" in apply_soon and "Co2" not in apply_soon
    assert "| Term | Deadline |" in text and "2027 - Summer" in text and "2026-12-20" in text


def test_apply_updates_fills_unknown_term(env):
    import json as _json
    from tailorbird.pipeline import apply_updates
    conn, m, _ = env
    j = job(1)
    j.structured = {}
    process(conn, j, m, load_known(conn))
    assert apply_updates(conn, {("boards", "1"): {"work_term": "2027 - Spring"}}) == 1
    st = _json.loads(conn.execute("SELECT structured_json FROM jobs").fetchone()[0])
    assert st["work_term"] == "2027 - Spring"
    assert apply_updates(conn, {("boards", "1"): {"work_term": "2027 - Summer"}}) == 0   # known terms not overwritten


def test_load_runs_uses_latest_run_and_notes_earlier_failures(tmp_path):
    from datetime import date
    from tailorbird.models import SourceResult
    from tailorbird.report import load_runs, save_run

    day = date(2026, 12, 17)
    save_run([SourceResult("boards", seen=1567, messages=["first"])], day, tmp_path)
    save_run([SourceResult("boards", seen=0, messages=["Error: timeout"], ok=False)], day, tmp_path)
    save_run([SourceResult("boards", seen=1544, already_known=506, messages=["latest"])], day, tmp_path)
    [res] = load_runs(day, tmp_path)
    assert res.seen == 1544 and res.already_known == 506 and res.ok
    assert res.messages == ["Latest of 3 runs today (1 earlier run failed)", "latest"]


def _row(conn, n):
    return conn.execute("SELECT * FROM jobs WHERE company=?", (f"Co{n}",)).fetchone()


def test_spring_ranks_above_summer_then_match_then_keywords(env):
    conn, m, _ = env
    k = load_known(conn)
    five = "Python, SQL, AWS, Kubernetes, Terraform"            # 80% projected, 5 keywords
    specs = [
        (1, "2027 - Summer", "Python, SQL, AWS, Kubernetes, Docker, Git"),   # Summer, higher match
        (2, "2027 - Spring", five),                                          # Spring, 80%, 5 kw
        (3, "2027 - Spring", five + ", Azure, GCP, Ruby, Python, SQL"),      # Spring, lower match
        (4, "2027 - Spring", "Python, SQL, AWS, Kubernetes, Terraform, Go, Rust, Swift, Scala, Java"),
    ]
    for n, term, desc in specs:
        j = job(n, title="Software Engineer Co-op", desc=desc)
        j.structured = {"work_term": term}
        process(conn, j, m, k)
    order = [r["company"] for r in ranked(conn)]
    assert order[-1] == "Co1"                                   # the only Summer job comes after every Spring job
    spring = [_row(conn, n) for n in (2, 3, 4)]
    assert all(r["company"] != "Co1" for r in spring)
    # within Spring: higher projected first; at equal projected, more keywords first
    projs = [(_row(conn, int(c[2:]))["match_projected"], _row(conn, int(c[2:]))["keyword_count"]) for c in order[:3]]
    assert projs == sorted(projs, key=lambda t: (-t[0], -t[1]))


def test_ties_broken_by_keyword_count(env):
    conn, m, _ = env
    k = load_known(conn)
    m2 = KeywordMatcher(skills={"can_defend": ["Python", "SQL", "AWS", "Docker", "Git", "Linux", "Kubernetes"],
                                "learning": []})
    for n, desc in [(1, "Python, SQL, AWS, Kubernetes, Docker"),
                    (2, "Python, SQL, AWS, Kubernetes, Docker, Git, Linux")]:
        j = job(n, title="Data Engineer Co-op", desc=desc)
        j.structured = {"work_term": "2027 - Spring"}
        process(conn, j, m2, k)
    assert [r["company"] for r in ranked(conn)] == ["Co2", "Co1"]   # both 100%; more keywords first


def test_apply_soon_split_by_term_and_filtered(env):
    from datetime import timedelta
    conn, m, tmp = env
    k = load_known(conn)
    today = date(2026, 12, 17)
    def add(n, term, days, desc="Python, SQL, AWS, Kubernetes, Terraform", title="Software Engineer Co-op"):
        j = job(n, title=title, desc=desc)
        j.structured = {"work_term": term}
        j.deadline = (today + timedelta(days=days)).isoformat()
        return process(conn, j, m, k)
    rows = [add(1, "2027 - Summer", 1), add(2, "2027 - Spring", 5), add(3, "2027 - Spring", 2),
            add(4, "2027 - Spring", 1, desc="Python, SQL"),                       # too few keywords
            add(5, "2027 - Spring", 1, title="Operations Co-op", desc="Python")]  # field unclear
    text = write_daily(conn, [SourceResult("boards")], rows, reports_dir=tmp, today=today).read_text()
    soon = text.split("## Apply soon")[1].split("\n## ")[0]
    spring, summer = soon.split("### Spring 2027 co-ops")[1].split("### Summer 2027 internships")
    assert spring.index("Co3") < spring.index("Co2")            # soonest deadline first
    assert "Co1" in summer and "Co1" not in spring
    assert "Co4" not in soon and "Co5" not in soon
    assert text.index("Co3") < text.index("Co1")                # Spring section comes first


def _fit_row(title, proj, kw, cd=None):
    return {"title": title, "match_projected": proj, "keyword_count": kw,
            "match_can_defend": proj if cd is None else cd}


def test_fit_score_title_relevance_and_evidence():
    from tailorbird.pipeline import fit_score
    core = fit_score(_fit_row("Software Engineer Co-op", 90, 10))
    neutral = fit_score(_fit_row("Implementation Co-op", 90, 10))
    assert core > neutral
    # specialty title with fewer than 5 can_defend skills ranks lower...
    scada_few = fit_score(_fit_row("SCADA Engineer Co-op", 100, 4))
    assert scada_few < fit_score(_fit_row("Data Engineer Co-op", 80, 8))
    # ...unless the posting names 5+ can_defend skills
    scada_many = fit_score(_fit_row("SCADA Engineer Co-op", 100, 8))
    assert scada_many > scada_few + 25
    # more keywords is stronger evidence at the same match %
    assert fit_score(_fit_row("Data Analyst Co-op", 100, 12)) > fit_score(_fit_row("Data Analyst Co-op", 100, 6))
    # a 1-keyword 100% match is weak evidence
    assert fit_score(_fit_row("Data Analyst Co-op", 100, 1)) < fit_score(_fit_row("Data Analyst Co-op", 60, 8))


def test_ranked_skips_expired_deadlines(env):
    conn, m, _ = env
    k = load_known(conn)
    old, fresh = job(1), job(2)
    old.deadline, fresh.deadline = "2026-12-01", "2027-01-15"
    process(conn, old, m, k), process(conn, fresh, m, k)
    process(conn, job(3), m, k)                                 # no deadline: kept
    assert sorted(r["company"] for r in ranked(conn, today="2026-12-18")) == ["Co2", "Co3"]
