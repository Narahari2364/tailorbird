import pytest

from tailorbird import filters
from tailorbird.filters import check_eligibility, check_target


@pytest.mark.parametrize("title,desc,keep,reason_part", [
    ("Software Engineer Intern - Summer 2027", "", True, None),
    ("Data Engineering Co-op (Spring 2027)", "", True, None),
    ("Machine Learning Intern", "Summer 2027 internship in Boston.", True, None),
    ("Software Engineer", "Full-time role for new grads.", False, "Not an internship"),
    ("Mechanical Engineering Intern - Summer 2027", "", False, "Out-of-scope"),
    ("Software Engineer Intern - Summer 2026", "", False, "Wrong term"),
    ("Data Analyst Co-op", "This co-op runs Fall 2026.", False, "Wrong term"),
    ("Marketing Intern", "Summer 2027", False, "Out-of-scope"),
    ("Marketing Analytics Intern", "Summer 2027", True, None),
])
def test_target(title, desc, keep, reason_part):
    r = check_target(title, desc)
    assert r.keep is keep
    if reason_part:
        assert reason_part in r.skip_reason


def test_target_flags_missing_term():
    assert "Term not stated" in check_target("Software Engineering Intern", "Join us!").flags


def test_target_skips_fall_2027():
    r = check_target("Software Co-op", "Fall 2027 co-op")
    assert not r.keep and "Fall 2027" in r.skip_reason
    r = check_target("Data Engineering Co-op", "", term="2027 - Fall", job_type="Co-op")
    assert not r.keep and "Fall 2027" in r.skip_reason


def test_security_flag_for_security_titles_that_are_software_or_data():
    # Samsung Knox Security: software title plus "Security"
    r = check_target("2027 Summer Intern, Software Engineer, Knox Security", "Build Android security features.",
                     term="2027 - Summer", job_type="Internship")
    assert r.keep and "security" in r.flags
    # A "Cybersecurity Co-op" posting: vague title, kept because the description names enough tools
    r = check_target("Cybersecurity Co-op", "Work with AWS, Azure, Kubernetes, Linux and SQL.",
                     term="2027 - Spring", job_type="Co-op")
    assert r.keep and "security" in r.flags
    # Security word but not a software/data role: still skipped
    assert not check_target("Security Guard Co-op", "Patrol the building.", term="2027 - Spring",
                            job_type="Co-op").keep
    # General IT stays out even with "Security" in the title
    assert not check_target("IT and Security Intern", "Help desk tickets.", term="2027 - Spring",
                            job_type="Internship").keep


@pytest.mark.parametrize("desc,status,reason_part", [
    ("Candidates must be a U.S. citizen.", "ineligible", "citizenship"),
    ("Open to US citizens or permanent residents only.", "ineligible", "citizenship"),
    ("This role requires an active Secret security clearance.", "ineligible", "clearance"),
    ("Position subject to ITAR regulations.", "ineligible", "ITAR"),
    ("We are unable to sponsor visas for this position.", "ineligible", "sponsorship"),
    ("Applicants must be able to work without current or future sponsorship.", "ineligible", "sponsorship"),
    ("We will not provide visa sponsorship now or in the future.", "ineligible", "sponsorship"),
    ("Open to students graduating between December 2026 and June 2027.", "ineligible", "Graduation"),
    ("Must graduate by May 2027.", "ineligible", "Graduation"),
    ("Students graduating between Dec 2027 and June 2028 are encouraged to apply.", "eligible", None),
    ("Must be authorized to work in the United States.", "eligible", "authorization"),
    ("Candidates must have unrestricted work authorization in the US.", "review", "Unrestricted"),
    ("Must be authorized to work in the US. We do not sponsor visas.", "ineligible", "sponsorship"),
    ("Must be authorized to work in the US; US citizens only.", "ineligible", "citizenship"),
    ("Sponsorship may be considered for exceptional candidates.", "review", "Sponsorship"),
    ("International students on F-1 CPT are welcome.", "eligible", None),
    ("Build data pipelines with Python.", "eligible", None),
    ("Not every project is sponsored by a client.", "review", None),
])
def test_eligibility(desc, status, reason_part):
    r = check_eligibility("Software Engineer Intern", desc)
    assert r.eligibility_status == status, r
    assert r.keep is (status != "ineligible")
    if reason_part:
        assert reason_part.lower() in (r.eligibility_reason or "").lower() + (r.skip_reason or "").lower()


@pytest.mark.parametrize("desc", [
    "Must be authorized to work in the United States.",
    "Applicants must be legally authorized to work in the U.S.",
    "Work authorization required.",
])
def test_us_work_authorization_alone_passes_with_note(desc):
    r = check_eligibility("Data Engineering Intern", desc)
    assert r.keep and r.eligibility_status == "eligible"
    assert filters.authorized_note() in r.flags


def test_authorization_note_reaches_review_flags(tmp_path):
    import json
    from tailorbird.db import init_db
    from tailorbird.keywords import KeywordMatcher
    from tailorbird.models import RawJob
    from tailorbird.pipeline import load_known, process
    conn = init_db(tmp_path / "t.db")
    job = RawJob(source="boards", company="Acme", title="Software Engineer Intern - Summer 2027",
                 url="https://x/1", description="Python. Must be authorized to work in the United States.")
    row = process(conn, job, KeywordMatcher(skills={"can_defend": ["Python"], "learning": []}), load_known(conn))
    assert row["status"] == "new" and row["eligibility_status"] == "eligible"
    assert filters.authorized_note() in json.loads(row["review_flags"])


@pytest.mark.parametrize("desc,status", [
    ("Undergraduate/Masters student in your penultimate year of study (2028 graduate).", "ineligible"),
    ("Open to the class of 2029.", "ineligible"),
    ("Students graduating in 2027 are encouraged to apply.", "eligible"),
    ("Must graduate by December 2028.", "eligible"),
])
def test_graduation_years(desc, status):
    assert check_eligibility("Software Engineer Intern", desc).eligibility_status == status


@pytest.mark.parametrize("title,keep,security", [
    ("Security Engineer Intern", True, True),
    ("Application Security Intern", True, True),
    ("Product Security Engineering Co-op", True, True),
    ("Cybersecurity Software Developer Intern", True, True),
    ("Detection Engineering Intern", True, True),
    ("IT Support Intern", False, False),
    ("Help Desk Co-op", False, False),
    ("Information Technology (IT) Summer Co-op", False, False),
    ("IT Operations Intern", False, False),
    ("Software Engineer Intern - IT Platforms", True, False),
])
def test_security_and_general_it(title, keep, security):
    r = check_target(title, "", term="2027 - Summer", job_type="Internship")
    assert r.keep is keep
    assert ("security" in r.flags) is security


@pytest.mark.parametrize("desc,keep", [
    ("PhD students only.", False),
    ("Open to Master's or PhD candidates only.", False),
    ("Must be currently pursuing a Master's degree in CS.", False),
    ("Master's degree required.", False),
    ("Graduate students only.", False),
    ("Currently pursuing a Master's degree or Bachelor's degree.", True),
    ("Pursuing a Bachelor's or Master's degree in Computer Science.", True),
    ("Bachelor's or Master's degree required.", True),
    ("Bachelor's/Master's degree required.", True),
    ("Master's degree preferred.", True),
])
def test_masters_phd_rule(desc, keep):
    r = check_eligibility("Data Intern", desc)
    assert r.keep is keep
    if not keep:
        assert r.skip_reason == "Requires a Master's or PhD"


@pytest.mark.parametrize("desc,keep", [
    ("Open to veterans only.", False),
    ("This is a DoD SkillBridge program.", False),
    ("Applicants must be a U.S. military veteran.", False),
    ("We welcome veterans and students.", True),
    ("Open to veterans and recent graduates.", True),
])
def test_veteran_only_rule(desc, keep):
    r = check_eligibility("Software Intern", desc)
    assert r.keep is keep
    if not keep:
        assert r.skip_reason == "Veteran-only program"


def test_defense_company_rule():
    r = check_eligibility("Software Engineering Intern", "Build tools.", "Lockheed Martin Corporation")
    assert not r.keep and "Lockheed Martin" in r.eligibility_reason
    assert not check_eligibility("Intern", "x", "RTX").keep
    assert check_eligibility("Intern", "x", "Dirty Water Media").keep       # no word match


def test_stock_adr_sponsor_is_not_a_visa_question():
    desc = ("Company blurb. The company has a sponsored Level 1 American Depositary Receipt program. "
            "The ADRs are traded over the counter.")
    r = check_eligibility("Software Engineer Co-op", desc)
    assert r.keep and r.eligibility_status != "review"


def test_event_sponsor_is_not_a_visa_question():
    r = check_eligibility("Data Analyst Intern", "Our hackathon has corporate sponsors and event sponsors.")
    assert r.eligibility_status != "review"


def test_visa_sponsor_wording_still_goes_to_review():
    r = check_eligibility("Data Analyst Intern", "We may consider sponsor arrangements case by case.")
    assert r.eligibility_status == "review"
