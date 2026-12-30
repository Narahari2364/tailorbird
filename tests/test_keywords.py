import pytest

from tailorbird.keywords import KeywordMatcher

SKILLS = {"can_defend": ["Python", "PostgreSQL", "React", "C", "C++", "AWS", "REST APIs", "RESTful Architecture",
                         "Git", "PySpark", "Node.js", "Express"],
          "learning": ["Kubernetes", "Go", "PyTorch"]}


@pytest.fixture
def m():
    return KeywordMatcher(skills=SKILLS)


@pytest.mark.parametrize("text,expected", [
    ("Postgres experience", "PostgreSQL"), ("POSTGRESQL", "PostgreSQL"), ("ReactJS", "React"),
    ("k8s clusters", "Kubernetes"), ("Golang services", "Go"), ("Apache Spark jobs", "PySpark"),
    ("RESTful services", "REST APIs"), ("Amazon Web Services", "AWS"), ("C, C++, Java", "C"),
    ("Node.js/Express", "Express"),
])
def test_variants(m, text, expected):
    assert expected in m.extract(text)


@pytest.mark.parametrize("text,not_expected", [
    ("JavaScript developer", "Java"), ("MySQL database", "SQL"), ("React Native app", "React"),
    ("Objective-C", "C"), ("C-level executives", "C"), ("R&D team", "R"), ("go to market", "Go"),
    ("American Express", "Express"), ("GitHub Actions", "Git"),
])
def test_no_false_positives(m, text, not_expected):
    assert not_expected not in m.extract(text)


def test_percentages(m):
    r = m.match("Python, Postgres, Kubernetes and Terraform")
    assert r.keywords == ["Kubernetes", "PostgreSQL", "Python", "Terraform"]
    assert r.can_defend == ["PostgreSQL", "Python"]
    assert r.learning == ["Kubernetes"]
    assert r.true_gaps == ["Terraform"]
    assert (r.pct_can_defend, r.pct_learning, r.pct_projected) == (50.0, 25.0, 75.0)


def test_no_keywords(m):
    r = m.match("We value teamwork.")
    assert r.keywords == [] and r.pct_projected is None


def test_skill_not_in_taxonomy_is_still_found():
    m = KeywordMatcher(skills={"can_defend": ["Zig"], "learning": []})
    assert m.match("Written in Zig").can_defend == ["Zig"]


def test_skills_fixture_loads():
    m = KeywordMatcher()
    assert "Python" in m.can_defend and "Kubernetes" in m.learning


def test_data_pipelines_count_as_etl():
    m = KeywordMatcher(skills={"can_defend": ["ETL"], "learning": []})
    r = m.match("Build data pipelines and maintain a data pipeline.")
    assert r.can_defend == ["ETL"] and r.true_gaps == []


def test_experimentation_is_not_ab_testing():
    m = KeywordMatcher(skills={"can_defend": [], "learning": []})
    assert "A/B Testing" not in m.extract("A culture of experimentation.")
    assert "A/B Testing" in m.extract("Run A/B tests on the checkout flow.")


def test_example_skills_file_is_valid():
    from tailorbird.config import PROFILE_DIR
    m = KeywordMatcher(PROFILE_DIR / "skills.example.json")
    assert "Python" in m.can_defend and m.learning
