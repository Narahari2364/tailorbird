"""Resume tailoring: facts parsing, honesty checks, planning, content rules. Uses a made-up profile."""

import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from tailorbird import facts as facts_mod
from tailorbird import guide as guide_mod
from tailorbird import honesty, pdf, tailor
from tailorbird.db import init_db
from tailorbird.keywords import KeywordMatcher

FACTS = """# Master Facts

## Contact
- Name: Test Person
- Location: Springfield, IL, USA
- Phone: 555-555-0100
- Email (use on all resumes): test@example.edu
- LinkedIn: linkedin.com/in/test
- GitHub: github.com/test

## Education

### Example University, Springfield, IL
- Bachelor of Science in Computer Science
- Expected graduation: December 2027
- GPA: 3.5/4.0
- Relevant coursework: Data Structures, Algorithms

## Experience

### Acme Corp: Software Intern
- Remote, USA. Jun 2024 to Aug 2024
- Built a Python service that processed 1,200+ files per day with PostgreSQL storage.
- Wrote 40 pytest tests for the ingestion code in GitHub Actions.
- Documented the service for the team.

## Projects

### Pipeline Project: Data Thing
- Stack: Python, SQL, Apache Airflow, Docker
- Engineered an ETL pipeline in Python and SQL loading 3,000+ rows into PostgreSQL with Apache Airflow.
- Deployed it with Docker and GitHub Actions, reaching a 99% data-quality pass rate.

### Web App
- Stack: React, Node.js, Express, MongoDB
- Built a React and Node.js app with REST APIs for 50 club members.
- Added JWT login and Express middleware for the club site.

### Android Game
- Stack: Kotlin, Android
- Made a Kotlin Android game with 3 levels.
- Tuned the game physics from play tests.

### Planned Thing
- Stack: Flutter
- Designed a Flutter app. (Planned, not shipped.)
- Sketched the screens.

### One Bullet App
- Stack: Flask
- Built a Flask page.
"""

SKILLS = {"can_defend": ["Python", "SQL", "PostgreSQL", "Apache Airflow", "Docker", "GitHub Actions", "pytest",
                         "React", "Node.js", "Express", "MongoDB", "REST APIs", "JWT", "Kotlin", "Android", "ETL",
                         "Data Quality", "Flask", "Object-Oriented Design", "Design Patterns", "Data Structures",
                         "Algorithms", "RESTful Architecture", "Debugging"],
          "learning": ["Kubernetes", "Kafka"]}


@pytest.fixture(autouse=True)
def neutral_guide(monkeypatch):
    """Tests never read the owner's real profile/resume_guide.md."""
    monkeypatch.setattr(tailor, "GUIDE", guide_mod.Guide())


@pytest.fixture
def f():
    return facts_mod.parse(FACTS)


@pytest.fixture
def m():
    return KeywordMatcher(skills=SKILLS)


@pytest.fixture
def job(tmp_path):
    conn = init_db(tmp_path / "t.db")
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, description, status) VALUES "
                 "('boards', 'abc123', 'Data Co, Inc.', 'Data Engineering Co-op', 'https://x/1', ?, 'new')",
                 ("We use Python, SQL, PostgreSQL, Apache Airflow, Docker, Kafka and Snowflake. ETL experience.",))
    conn.commit()
    yield conn, conn.execute("SELECT * FROM jobs").fetchone()
    conn.close()


def test_parse_facts(f):
    assert f.contact["name"] == "Test Person" and f.contact["email"] == "test@example.edu"
    assert f.education[0].dates == "Expected December 2027" and f.education[0].gpa == "3.5/4.0"
    acme = f.experience[0]
    assert acme.name == "Acme Corp" and acme.subtitle == "Software Intern" and "Jun 2024" in acme.meta
    assert len(acme.bullets) == 3
    p = f.entry("pipeline-project")
    assert p.stack == ["Python", "SQL", "Apache Airflow", "Docker"] and len(p.bullets) == 2
    assert len(f.entry("planned-thing").usable_bullets) == 1


# ---- honesty -------------------------------------------------------------------------------------

def check(text, f, m, key="pipeline-project"):
    return honesty.check_text(text, f.entry(key).text, m)


def test_honest_rewrite_passes(f, m):
    assert check("To automate loading, I engineered an ETL pipeline in Python and SQL that moves 3,000+ rows "
                 "into PostgreSQL with Apache Airflow.", f, m) == []


def test_rejects_new_number(f, m):
    assert any("number not in facts: 5000" in p for p in
               check("Engineered an ETL pipeline loading 5,000+ rows into PostgreSQL.", f, m))


def test_rejects_number_from_another_section(f, m):
    # 1,200 is real, but it belongs to the Acme job, not this project
    assert any("1200" in p for p in check("Engineered an ETL pipeline loading 1,200+ rows into PostgreSQL.", f, m))


def test_rejects_tool_not_in_section(f, m):
    probs = check("Engineered an ETL pipeline in Python with React dashboards.", f, m)
    assert any("tool not in this section of facts: React" in p for p in probs)


def test_rejects_learning_and_gap_tools(f, m):
    probs = check("Engineered an ETL pipeline streaming through Kafka into Snowflake.", f, m)
    assert any("learning skill outside the Learning line: Kafka" in p for p in probs)
    assert any("tool not in can_defend: Snowflake" in p for p in probs)


def test_rejects_new_claims(f, m):
    probs = check("Led a team that scaled the ETL pipeline for enterprise customers.", f, m)
    for word in ("Led", "team", "scaled", "enterprise", "customers"):
        assert any(f"'{word}'" in p for p in probs), word


def test_rejects_spelled_out_quantity(f, m):
    assert any("thousands" in p for p in check("Engineered an ETL pipeline loading thousands of rows.", f, m))


def test_rejects_style_problems(f, m):
    probs = check("Engineered an ETL pipeline — in Python  and SQL", f, m)
    assert {"contains an em or en dash", "contains a double space", "does not end with a period"} <= set(probs)
    assert any("too long" in p for p in check("Engineered an ETL pipeline in Python. " * 8, f, m))


# ---- planning and content -------------------------------------------------------------------------

def test_plan_picks_relevant_projects_with_two_real_bullets(job, f, m):
    conn, row = job
    plan = tailor.make_plan(row, f, m, n_projects=4)
    keys = [p.entry.key for p in plan.projects]
    assert keys[0] == "pipeline-project"
    assert "planned-thing" not in keys and "one-bullet-app" not in keys
    assert all(len(p.bullet_idx) == 2 for p in plan.projects)
    assert plan.learning == ["Kafka"] and "Snowflake" in plan.gaps


def test_content_rules(job, f, m):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    final, summary, problems = tailor.apply_rewrites(plan, f, m, None)
    assert problems == []
    c = tailor.build_content(plan, f, m, final, summary)
    labels = [s["label"] for s in c["skills"]]
    assert "Development Concepts" in labels
    dev = next(s for s in c["skills"] if s["label"] == "Development Concepts")["value"]
    assert dev == ", ".join(tailor.DEVELOPMENT_CONCEPTS)
    learning = next(s for s in c["skills"] if s["label"] == "Learning")["value"]
    assert learning == "Kafka"
    other = " ".join(s["value"] for s in c["skills"] if s["label"] != "Learning")
    assert "Kafka" not in other and "Snowflake" not in json.dumps(c)
    assert c["contact"][0] == "Springfield, IL" and c["contact"][2] == "test@example.edu"
    assert all(len(p["bullets"]) == 2 for p in c["projects"])
    assert c["experience"][0]["role"] == "Software Intern (Remote, USA)"
    assert c["experience"][0]["dates"] == "Jun 2024 - Aug 2024"
    text = json.dumps(c)
    assert "—" not in text and "  " not in text


def test_build_refuses_dishonest_rewrite(job, f, m, tmp_path):
    conn, row = job
    bad = {"bullets": {"pipeline-project#0": "Led a team building a Kafka pipeline for 10,000 users."}}
    with pytest.raises(tailor.TailorError) as e:
        tailor.build(conn, row["id"], f, m, bad, out_dir=tmp_path / "resumes")
    msg = str(e.value)
    assert "Honesty check failed" in msg and "10000" in msg and "Kafka" in msg
    assert not (tmp_path / "resumes").exists()
    assert conn.execute("SELECT status FROM jobs").fetchone()[0] == "new"


def test_rewrite_for_unchosen_bullet_is_rejected(job, f, m):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    _, _, problems = tailor.apply_rewrites(plan, f, m, {"bullets": {"planned-thing#0": "Designed a Flutter app."}})
    assert any("not one of the bullets chosen" in p for p in problems)


def test_coverage_counts_only_whats_on_the_resume(job, f, m):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    final, summary, _ = tailor.apply_rewrites(plan, f, m, None)
    cov = tailor.coverage(plan, tailor.build_content(plan, f, m, final, summary), m)
    assert "Kafka" in cov["learning_shown"] and "Snowflake" in cov["gaps"]
    assert cov["match_pct"] == round(100 * (len(cov["can_defend_shown"]) + 1) / cov["job_keywords"], 1)


def test_filename(job, f):
    _, row = job
    assert tailor.resume_filename(f, row) == "Test_Person_Data_Engineering_Co-op_Data_abc123.pdf"


def test_word_diff_marks_changes():
    d = tailor._word_diff("Built a Python service.", "To automate intake, I built a Python service.")
    assert "~~Built~~" in d and "**To automate intake, I built**" in d


def test_brief_and_rewrite_skeleton(job, f, m, tmp_path):
    conn, row = job
    brief = tailor.write_brief(conn, row["id"], f, m, out_dir=tmp_path)
    skeleton = json.loads((brief.parent / "rewrite.json").read_text())
    assert "pipeline-project#0" in skeleton["bullets"] and "Snowflake" in brief.read_text()


# ---- rendering and conversion ----------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("node") or not (tailor.PROJECT_ROOT / "node_modules" / "docx").exists(),
                    reason="node and the docx package are needed")
def test_layout_renders_docx(job, f, m, tmp_path):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    final, summary, _ = tailor.apply_rewrites(plan, f, m, None)
    out = tmp_path / "r.docx"
    tailor.render_docx(tailor.build_content(plan, f, m, final, summary), out)
    assert out.stat().st_size > 1000


def test_conversion_falls_back_to_libreoffice(monkeypatch, tmp_path):
    def word_fails(docx, out, timeout=60):
        raise pdf.ConversionError("Word took longer than 60s (likely a dialog)")
    used = []
    monkeypatch.setattr(pdf, "word_to_pdf", word_fails)
    monkeypatch.setattr(pdf, "libreoffice_to_pdf", lambda d, o, timeout=120: used.append("lo"))
    assert pdf.to_pdf(tmp_path / "a.docx", tmp_path / "a.pdf") == "libreoffice" and used == ["lo"]


def test_conversion_reports_both_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf, "word_to_pdf", lambda *a, **k: (_ for _ in ()).throw(pdf.ConversionError("Word failed")))
    monkeypatch.setattr(pdf, "_soffice", lambda: None)
    with pytest.raises(pdf.ConversionError) as e:
        pdf.to_pdf(tmp_path / "a.docx", tmp_path / "a.pdf")
    assert "Word failed" in str(e.value) and "LibreOffice is not installed" in str(e.value)


def test_word_not_killed_if_it_was_already_open(monkeypatch, tmp_path):
    import subprocess
    calls = []
    monkeypatch.setattr(pdf, "WORD_SANDBOX", tmp_path / "sandbox")
    monkeypatch.setattr(pdf, "_word_running", lambda: True)
    monkeypatch.setattr(pdf, "_can_use_word", lambda: True)          # the Word path, even on a CI runner

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        if cmd[0] == "osascript":
            raise subprocess.TimeoutExpired(cmd, 60)
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(pdf.subprocess, "run", fake_run)
    (tmp_path / "a.docx").write_bytes(b"x")
    with pytest.raises(pdf.ConversionError) as e:
        pdf.word_to_pdf(tmp_path / "a.docx", tmp_path / "a.pdf")
    assert "left running" in str(e.value) and "pkill" not in calls


# ---- automatic rewrites (fake Claude) ---------------------------------------------------------------

from tailorbird import rewriter


def _items(job, f, m):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    return [(tailor.bullet_key(p.entry, i), p.entry.text, p.entry.bullets[i])
            for p in plan.experience + plan.projects for i in p.bullet_idx]


def _checks(f, m):
    return (lambda text, sec: honesty.check_bullet(text, sec, m, guide_mod.DEFAULT_BANNED_OPENERS),
            lambda text: honesty.check_summary(text, f.raw, m, 3, [p.name for p in f.projects]))


def _reply(bullets, summary="Computer Science student at Example University."):
    return "```json\n" + json.dumps({"summary": summary, "bullets": bullets}) + "\n```"


def test_rewrite_passes_first_try(job, f, m):
    items = _items(job, f, m)
    prompts = []
    def fake(prompt):
        prompts.append(prompt)
        return _reply({k: orig for k, _, orig in items})          # originals always pass
    res = rewriter.rewrite_job("Data Co-op", "Data Co", ["Python"], "posting", items, "facts", *_checks(f, m), call=fake)
    assert res.ok and res.tries == 1 and len(prompts) == 1
    assert "STAR" in prompts[0] and items[0][0] in prompts[0]


def test_rewrite_retries_only_failed_bullets(job, f, m):
    items = _items(job, f, m)
    bad_key = items[0][0]
    prompts = []
    def fake(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            out = {k: orig for k, _, orig in items}
            out[bad_key] = "Led a team of 9 engineers."            # fails: claim + number
            return _reply(out)
        return _reply({bad_key: items[0][2]}, summary="")
    res = rewriter.rewrite_job("Data Co-op", "Data Co", [], "posting", items, "facts", *_checks(f, m), call=fake)
    assert res.ok and res.tries == 2
    retry = prompts[1]
    assert bad_key in retry and "number not in facts: 9" in retry
    assert all(k not in retry for k, _, _ in items[1:])        # only the failed bullet was sent back


def test_rewrite_flags_after_three_tries(job, f, m):
    items = _items(job, f, m)
    calls = []
    def fake(prompt):
        calls.append(prompt)
        return _reply({k: "Scaled it to millions of users." for k, _, _ in items})
    res = rewriter.rewrite_job("Data Co-op", "Data Co", [], "posting", items, "facts", *_checks(f, m), call=fake)
    assert not res.ok and res.tries == 3 and len(calls) == 3 and res.failed


def test_auto_flags_job_and_builds_nothing(job, f, m, tmp_path, monkeypatch):
    conn, row = job
    def fake_render(content, workdir, stem):                     # no Word or LibreOffice needed
        out = workdir / f"{stem}.pdf"
        out.write_bytes(b"%PDF")
        workdir.joinpath(f"{stem}.docx").write_bytes(b"docx")
        return tailor.Rendered(out, workdir / f"{stem}.docx", "word", pdf.PageCheck(1, 8.0), {}, 1)
    monkeypatch.setattr(tailor, "render_filled", fake_render)
    monkeypatch.setattr(tailor, "measure", lambda content, workdir, stem: pdf.PageCheck(1, 40.0))
    fake = lambda prompt: _reply({}, summary="")                 # never returns bullets
    with pytest.raises(tailor.TailorFlagged):
        tailor.auto(conn, row["id"], f, m, call=fake, out_dir=tmp_path / "resumes", tailor_dir=tmp_path / "t")
    assert (tmp_path / "t" / str(row["id"]) / "flagged.json").exists()
    assert not (tmp_path / "resumes").exists()
    assert conn.execute("SELECT status FROM jobs").fetchone()[0] == "new"


def test_parse_reply_and_env():
    assert rewriter.parse_reply('Sure:\n{"summary": "x", "bullets": {"a#0": "y."}}')["bullets"] == {"a#0": "y."}
    with pytest.raises(rewriter.RewriteError):
        rewriter.parse_reply("no json here")
    import os
    os.environ["CLAUDECODE"] = "1"
    try:
        assert "CLAUDECODE" not in rewriter._claude_env()
    finally:
        del os.environ["CLAUDECODE"]


def test_not_logged_in_message(monkeypatch):
    import subprocess
    out = json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})
    monkeypatch.setattr(rewriter.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, out, ""))
    monkeypatch.setattr(rewriter.shutil, "which", lambda name: "/bin/echo")
    with pytest.raises(rewriter.RewriteError) as e:
        rewriter.call_claude("hi")
    assert "Not logged in" in str(e.value) and "/login" in str(e.value)


def test_converter_reported_is_the_one_that_made_the_final_pdf(monkeypatch, tmp_path):
    seq = iter(["libreoffice", "word", "word", "word"])
    monkeypatch.setattr(tailor, "render_docx", lambda content, out: out.write_bytes(b"x"))
    monkeypatch.setattr(pdf, "to_pdf", lambda d, o: next(seq))
    gaps = iter([pdf.PageCheck(1, 40.0), pdf.PageCheck(1, 6.0)])
    monkeypatch.setattr(pdf, "check_pages", lambda p: next(gaps))
    content = {"summary": "", "education": [], "experience": [], "projects": [], "skills": [{"label": "a", "value": "b"}]}
    r = tailor.render_filled(content, tmp_path, "x")
    assert r.converter == "word" and r.check.full_page


# ---- resume guide -----------------------------------------------------------------------------------

GUIDE = """# Guide

## Bullet style
- STAR style.
- Never open with weak phrases: "Responsible for", "Worked on", "For the X project".

## Summary
- Maximum 2 sentences. No list of project names.

## Which projects to pick, by role type
- Mobile: Android Game (Kotlin), Web App.
- Data engineering: Pipeline Project, Web App.
- Do not use Web App for anything (example).
"""


def test_guide_parse():
    g = guide_mod.parse(GUIDE)
    assert [r.label for r in g.role_types] == ["Mobile", "Data engineering"]
    assert g.role_types[0].projects == ["Android Game", "Web App"]
    assert g.banned_openers == ["Responsible for", "Worked on", "For the X project"]
    assert g.max_summary_sentences == 2 and g.avoid
    assert "STAR" in g.section("Bullet style")


def test_guide_steers_project_choice(job, f, m, monkeypatch):
    conn, row = job
    conn.execute("UPDATE jobs SET title = 'Mobile Developer Co-op', description = 'Python and SQL. Build our "
                 "Android app.' WHERE id = ?", (row["id"],))
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
    without = [p.entry.key for p in tailor.make_plan(row, f, m, n_projects=2).projects]
    monkeypatch.setattr(tailor, "GUIDE", guide_mod.parse(GUIDE))
    plan = tailor.make_plan(row, f, m, n_projects=2)
    keys = [p.entry.key for p in plan.projects]
    assert keys[0] == "android-game" and "android-game" not in without[:1]
    assert "web-app" not in keys                         # the guide's "Do not use" line wins
    assert any("Mobile" in n for n in plan.notes)


def test_banned_openers_and_action_verbs():
    banned = guide_mod.DEFAULT_BANNED_OPENERS
    assert any("banned opener" in p for p in honesty.check_opener("For the Web App, built a page.", banned))
    assert any("banned opener" in p for p in honesty.check_opener("Responsible for the ETL jobs.", banned))
    assert any("action verb" in p for p in honesty.check_opener("The club needed a site, so I built one.", banned))
    for ok in ("Built a page.", "Engineered a pipeline.", "To automate loading, I built a job.",
               "Independently architected a service."):
        assert honesty.check_opener(ok, banned) == [], ok


def test_summary_sentence_limit_and_project_list(f, m):
    names = [p.name for p in f.projects]
    long = "I build data tools. I like Python. I use SQL. I test with pytest."
    assert any("4 sentences (max 3)" in p for p in honesty.check_summary(long, f.raw, m, 3, names))
    listed = "Built Pipeline Project and Web App with Python."
    assert any("lists project names" in p for p in honesty.check_summary(listed, f.raw, m, 3, names))
    assert honesty.sentences("Reached 4.5s finality at $0.01. Done.") == ["Reached 4.5s finality at $0.01.", "Done."]


def test_build_rejects_banned_opener_and_long_summary(job, f, m, tmp_path):
    conn, row = job
    plan = tailor.make_plan(row, f, m)
    key = tailor.bullet_key(plan.projects[0].entry, plan.projects[0].bullet_idx[0])
    bad = {"summary": "One. Two. Three. Four.",
           "bullets": {key: "For the Pipeline Project, engineered an ETL pipeline in Python and SQL."}}
    with pytest.raises(tailor.TailorError) as e:
        tailor.build(conn, row["id"], f, m, bad, out_dir=tmp_path / "r")
    assert "banned opener" in str(e.value) and "4 sentences" in str(e.value)


def test_prompt_carries_guide_rules():
    g = guide_mod.parse(GUIDE)
    rules = rewriter.rules_text(g.section("Bullet style"), g.section("Summary"))
    assert "For the X project" in rules and "Maximum 2 sentences" in rules


# ---- page fill ----------------------------------------------------------------------------------------

def _fake_measure(per_line_gap):
    """Gap shrinks by one line per bullet; more than 12 bullets spills to page 2."""
    def measure(content, workdir, stem):
        bullets = sum(len(x["bullets"]) for x in content["experience"] + content["projects"])
        bullets += len(content["projects"])           # each project heading takes a line too
        gap = 200 - per_line_gap * bullets
        return pdf.PageCheck(1 if gap >= 0 else 2, max(gap, 0.0))
    return measure


def test_large_gap_adds_real_content(job, f, m, monkeypatch, tmp_path):
    conn, row = job
    monkeypatch.setattr(tailor, "measure", _fake_measure(tailor.LINE_PT))
    size, notes = tailor.fit_size(row, f, m, None, tmp_path, "x", start=(2, 2))
    assert size != (2, 2) and any("added" in n for n in notes)
    max_exp, n_proj = tailor._limits(f)
    assert size[0] <= max_exp and size[1] <= n_proj


def test_small_gap_keeps_size(job, f, m, monkeypatch, tmp_path):
    conn, row = job
    monkeypatch.setattr(tailor, "measure", lambda c, w, s: pdf.PageCheck(1, tailor.LARGE_GAP_PT - 1))
    size, notes = tailor.fit_size(row, f, m, None, tmp_path, "x", start=(2, 2))
    assert size == (2, 2) and notes == []


def test_overflow_drops_experience_bullet(job, f, m, monkeypatch, tmp_path):
    conn, row = job
    calls = []
    def measure(content, w, s):
        calls.append(len(content["experience"][0]["bullets"]))
        return pdf.PageCheck(2 if calls[-1] > 2 else 1, 10.0)
    monkeypatch.setattr(tailor, "measure", measure)
    size, notes = tailor.fit_size(row, f, m, None, tmp_path, "x", start=(3, 2))
    assert size[0] == 2 and any("dropped" in n for n in notes)


def test_addition_that_overflows_is_not_kept(job, f, m, monkeypatch, tmp_path):
    conn, row = job
    def measure(content, w, s):
        big = len(content["projects"]) > 2 or len(content["experience"][0]["bullets"]) > 2
        return pdf.PageCheck(2, 0.0) if big else pdf.PageCheck(1, 80.0)
    monkeypatch.setattr(tailor, "measure", measure)
    size, notes = tailor.fit_size(row, f, m, None, tmp_path, "x", start=(2, 2))
    assert size == (2, 2) and any("no extra bullet or project fits" in n for n in notes)


def test_trim_after_rewrite_drops_rewrites_for_removed_bullets(job, f, m, monkeypatch, tmp_path):
    """Rewrites came out longer: build trims a bullet, and the rewrite for that bullet must not block the build."""
    conn, row = job
    plan = tailor.make_plan(row, f, m, experience_bullets=3, n_projects=2)
    exp = plan.experience[0]
    rewrite = {"summary": "", "bullets": {tailor.bullet_key(exp.entry, i): exp.entry.bullets[i]
                                          for i in exp.bullet_idx}}
    def fake_render(content, workdir, stem):
        one = len(content["experience"][0]["bullets"]) <= 2
        out = workdir / f"{stem}.pdf"
        out.write_bytes(b"%PDF")
        workdir.joinpath(f"{stem}.docx").write_bytes(b"docx")
        return tailor.Rendered(out, workdir / f"{stem}.docx", "word", pdf.PageCheck(1 if one else 2, 8.0), {}, 1)
    monkeypatch.setattr(tailor, "render_filled", fake_render)
    out = tailor.build(conn, row["id"], f, m, rewrite, out_dir=tmp_path / "r", size=(3, 2))
    assert out["size"]["experience_bullets"] == 2
    assert any("trimmed" in n for n in out["fill"])


def test_summary_character_cap(f, m):
    long = "I build reliable data tools in Python and SQL for analytics teams " * 8
    assert any("characters (max" in p for p in honesty.check_summary(long.strip() + ".", f.raw, m, 3, []))


def test_fact_lines_are_source_material_not_bullets():
    text = ("## Projects\n\n### Demo App: Tagline\n- Stack: Python\n- Fact: Team of 5 people.\n"
            "- Built a Python tool for a team of 5 people.\n- Wrote tests for the tool.\n")
    e = facts_mod.parse(text).projects[0]
    assert e.facts == ["Team of 5 people."]
    assert e.bullets == ["Built a Python tool for a team of 5 people.", "Wrote tests for the tool."]
    assert "Team of 5 people." in e.text


def test_prefer_forces_a_project_into_the_plan(job, f, m, monkeypatch):
    conn, row = job
    base = [p.entry.key for p in tailor.make_plan(row, f, m, n_projects=1).projects]
    other = next(p.key for p in f.projects if p.key not in base and len(p.usable_bullets) >= 2)
    monkeypatch.setattr(tailor, "PREFER", {other})
    assert [p.entry.key for p in tailor.make_plan(row, f, m, n_projects=1).projects] == [other]


LEAD_GUIDE = """# Guide

## Which projects to pick, by role type
- Full-stack / software engineering: Web App, Pipeline Project.
- Data engineering: Pipeline Project, Android Game, Web App.
"""


def _job_row(conn, title, desc):
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, description, status) VALUES "
                 "('boards', ?, 'X Co', ?, 'https://x/2', ?, 'new')", (title, title, desc))
    return conn.execute("SELECT * FROM jobs WHERE title = ?", (title,)).fetchone()


def test_data_role_leads_with_guide_data_projects(job, f, m, monkeypatch):
    conn, _ = job
    monkeypatch.setattr(tailor, "GUIDE", guide_mod.parse(LEAD_GUIDE))
    # Title names both software and a data platform: the data role is the main one.
    row = _job_row(conn, "Software Engineering Co-op (Data Platform)", "React, Node.js, Express, MongoDB, JWT, REST APIs.")
    names = [p.entry.name for p in tailor.make_plan(row, f, m, n_projects=3).projects]
    assert names[:2] == ["Pipeline Project", "Android Game"]


def test_software_role_leads_with_guide_first_project(job, f, m, monkeypatch):
    conn, _ = job
    monkeypatch.setattr(tailor, "GUIDE", guide_mod.parse(LEAD_GUIDE))
    row = _job_row(conn, "Software Engineer Intern", "Python, SQL, PostgreSQL, Apache Airflow, Docker, ETL.")
    names = [p.entry.name for p in tailor.make_plan(row, f, m, n_projects=2).projects]
    assert names[0] == "Web App"


def test_filename_at_most_80_chars_safe_chars_and_short_id(job, f):
    conn, _ = job
    title = ("Senior Full-Stack & C++/C# Software Engineering Co-op (Spring 2027) - Platform, Payments "
             "and Developer Experience (Remote)")
    company = "The Extremely Long Name Holdings International Technology Group, Inc. (Boston Office)"
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, description, status, structured_json) "
                 "VALUES ('boards', ?, ?, ?, 'https://x/3', 'x', 'new', ?)",
                 ("0123456789abcdef0123456789abcdef", company, title, json.dumps({})))
    row = conn.execute("SELECT * FROM jobs WHERE external_id LIKE '0123%'").fetchone()
    name = tailor.resume_filename(f, row)
    assert len(name) <= tailor.MAX_FILENAME == 80
    assert re.fullmatch(r"[A-Za-z0-9_-]+\.pdf", name)
    assert name.startswith("Test_Person_Senior_Full-Stack") and name.endswith("_012345.pdf")
    assert "2027" not in name and "Inc" not in name and "Spring" not in name


def test_filename_falls_back_to_first_six_of_job_id(job, f):
    conn, row = job
    conn.execute("UPDATE jobs SET external_id = '95eed58b1f4a23293e61a7324414eb45', structured_json = NULL")
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert tailor.resume_filename(f, row).endswith("_95eed5.pdf")


def test_skill_groups_place_new_skills(tmp_path):
    p = tmp_path / "skills.json"
    p.write_text(json.dumps({"can_defend": ["Python", "React", "Next.js", "TensorFlow", "Pandas", "Docker", "pytest",
                                            "Some Niche Tool"], "learning": []}))
    groups = dict(tailor.build_skills([], KeywordMatcher(p)))
    assert "Next.js" in groups["Full-Stack & Web"] and "TensorFlow" in groups["AI/ML"]
    assert "Pandas" in groups["Data Analysis & Visualization"] and "Docker" in groups["Cloud & DevOps"]
    assert set(groups["Testing & Tools"]) == {"pytest", "Some Niche Tool"}     # unlisted skills land here


def test_marked_applied_is_never_tailored_again(job, f, m, tmp_path):
    from tailorbird import applications
    conn, row = job
    conn.execute("INSERT INTO applications (job_id, resume_path, status, notes) VALUES (?, 'x.pdf', 'tailored', '{}')",
                 (row["id"],))
    applications.mark_applied(conn, row["id"], "applied manually")
    app = conn.execute("SELECT * FROM applications WHERE job_id = ?", (row["id"],)).fetchone()
    assert app["status"] == "applied" and app["applied_at"]
    assert json.loads(app["notes"])["owner_note"] == "applied manually"
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (row["id"],)).fetchone()[0] == "applied"
    with pytest.raises(tailor.TailorError, match="already applied"):
        tailor.build(conn, row["id"], f, m, None, out_dir=tmp_path / "r")


def test_skip_and_retailor_commands(job, f, m, tmp_path):
    from tailorbird import applications
    conn, row = job
    conn.execute("UPDATE jobs SET status = 'tailored', deadline = '2099-02-01'")
    applications.mark_retailor(conn, row["id"])
    r = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
    assert r["status"] == "new" and applications.needs_retailor(r)
    # a re-tailor job outranks an otherwise better open job, soonest deadline first
    conn.execute("INSERT INTO jobs (source, external_id, company, title, url, description, status, deadline, "
                 "match_projected, keyword_count) VALUES ('boards', 'zz', 'Other', 'Software Engineer Co-op', "
                 "'https://x/9', 'Python', 'new', '2099-01-01', 100, 15)")
    conn.commit()
    from tailorbird.pipeline import ranked
    everything = ranked(conn)
    redo = [j["id"] for j in everything if applications.needs_retailor(j)]
    assert redo == [row["id"]]
    applications.mark_skipped(conn, row["id"], "weak fit")
    r = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
    assert r["status"] == "skipped" and r["skip_reason"] == "Owner: weak fit"


def test_compact_skills_keeps_every_job_skill():
    from tailorbird.tailor import Plan, compact_skills
    plan = Plan(None, ["SQL", "Docker"], [], [], [("Languages", ["SQL", "Python", "Java", "C", "R", "Go", "C++"]),
                                                ("Cloud & DevOps", ["Git", "Docker", "AWS", "Linux"])], [], [])
    compact_skills(plan, filler=2)
    assert plan.skills == [("Languages", ["SQL", "Python", "Java"]), ("Cloud & DevOps", ["Docker", "Git", "AWS"])]
