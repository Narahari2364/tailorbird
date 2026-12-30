"""Parse profile/facts.md (the source of truth) into structured pieces for resume building.

Expected layout (see profile/facts.example.md):
  ## Contact            - Key: value lines
  ## Education          ### School, City, ST   then bullets (degree, dates, GPA, coursework)
  ## Experience         ### Company: Role      first bullet "Location. Mon YYYY to Mon YYYY", then achievements
  ## Projects           ### Name: Subtitle     "- Stack: a, b, c", then achievements
Bullets marked "(Planned, not shipped.)" are never used on a resume.
Lines starting "- Fact:" are supporting facts (team size, placement, ...): they count as source material for the
honesty check but are never used as a resume bullet on their own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from tailorbird.config import PROFILE_DIR

FACTS_PATH = PROFILE_DIR / "facts.md"
_UNUSABLE = re.compile(r"\bplanned,? not shipped\b", re.I)


@dataclass
class Entry:
    """An experience or project section of facts.md."""
    key: str                      # stable id, e.g. "stock-market-etl-pipeline"
    title: str                    # heading text after "### "
    name: str                     # project/company name (before ":")
    subtitle: str = ""            # role or project tagline (after ":")
    meta: str = ""                # experience: "Remote. Jan 2024 to Apr 2024"
    stack: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)     # "- Fact:" lines: source material, never a bullet

    @property
    def text(self) -> str:
        """All of this section's facts, used to check that rewritten bullets stay within them."""
        return "\n".join([self.title, self.meta, ", ".join(self.stack), *self.facts, *self.bullets])

    @property
    def usable_bullets(self) -> list[str]:
        return [b for b in self.bullets if not _UNUSABLE.search(b)]


@dataclass
class School:
    name: str
    location: str
    degree: str = ""
    dates: str = ""
    gpa: str = ""
    coursework: str = ""


@dataclass
class Facts:
    raw: str
    contact: dict[str, str]
    education: list[School]
    experience: list[Entry]
    projects: list[Entry]

    def entry(self, key: str) -> Entry:
        for e in self.experience + self.projects:
            if e.key == key:
                return e
        raise KeyError(key)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _sections(text: str, level: str) -> list[tuple[str, str]]:
    parts = re.split(rf"^{level} (.+)$", text, flags=re.M)
    return [(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts), 2)]


def _bullets(body: str) -> list[str]:
    return [m.strip() for m in re.findall(r"^- (.+)$", body, flags=re.M)]


def _entry(title: str, body: str, experience: bool) -> Entry:
    name, _, subtitle = title.partition(":")
    e = Entry(key=slug(name), title=title, name=name.strip(), subtitle=subtitle.strip())
    bullets = _bullets(body)
    if experience and bullets:
        e.meta = bullets.pop(0)
    if bullets and bullets[0].lower().startswith("stack:"):
        e.stack = [s.strip() for s in bullets.pop(0).split(":", 1)[1].split(",") if s.strip()]
    e.facts = [b.split(":", 1)[1].strip() for b in bullets if b.lower().startswith("fact:")]
    e.bullets = [b for b in bullets if not b.lower().startswith("fact:")]
    return e


def parse(text: str) -> Facts:
    top = dict(_sections(text, "##"))
    contact = {}
    for line in _bullets(top.get("Contact", "")):
        k, _, v = line.partition(":")
        contact[re.sub(r"\s*\(.*\)", "", k).strip().lower()] = v.strip()

    schools = []
    for title, body in _sections(top.get("Education", ""), "###"):
        name, _, location = title.partition(",")
        s = School(name=name.strip(), location=location.strip())
        for b in _bullets(body):
            low = b.lower()
            if low.startswith("gpa:"):
                s.gpa = b.split(":", 1)[1].strip()
            elif low.startswith("relevant coursework:"):
                s.coursework = b.split(":", 1)[1].strip()
            elif low.startswith("expected graduation:"):
                s.dates = "Expected " + b.split(":", 1)[1].strip()
            elif re.search(r"\b(19|20)\d\d\b", b) and not s.dates:
                s.dates = b.replace(" to ", " - ")
            elif not s.degree:
                s.degree = b
        schools.append(s)

    experience = [_entry(t, b, True) for t, b in _sections(top.get("Experience", ""), "###")]
    projects = [_entry(t, b, False) for t, b in _sections(top.get("Projects", ""), "###")]
    return Facts(raw=text, contact=contact, education=schools, experience=experience, projects=projects)


def load(path: Path = FACTS_PATH) -> Facts:
    return parse(path.read_text())
