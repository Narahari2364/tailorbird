"""Read profile/resume_guide.md (git-ignored): your resume rules and project-selection strategy.

Used by tailoring for:
  - "Which projects to pick, by role type": role type -> preferred projects, in order
  - "Bullet style" and "Summary": passed to the rewrite prompt word for word
  - banned bullet openers and the summary sentence limit: enforced by tailorbird.honesty
If the file is missing, tailoring still works with neutral defaults.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from tailorbird.config import PROFILE_DIR

GUIDE_PATH = PROFILE_DIR / "resume_guide.md"

DEFAULT_BANNED_OPENERS = ["Responsible for", "Helped with", "Assisted in", "Worked on", "For the X project"]
DEFAULT_SUMMARY_SENTENCES = 3

# Extra words that signal a role type in a posting, keyed by a word in the guide's role-type label.
_ROLE_HINTS = {
    "full-stack": r"full[\s-]?stack|front[\s-]?end|back[\s-]?end|web",
    "software": r"software|developer|SWE\b",
    "data engineering": r"data engineer\w*|ETL|ELT|pipeline|data platform|warehouse",
    "data science": r"data scien\w*",
    "analytics": r"analytic\w*|analyst|business intelligence|\bBI\b",
    "visualization": r"visuali[sz]\w*|dashboard\w*",
    "ai/ml": r"\bAI\b|\bML\b|machine learning|artificial intelligence|deep learning|model\w*",
    "applied ai": r"applied ai|\bAI\b engineer\w*",
    "agentic": r"agent\w*|agentic|generative|gen[\s-]?ai|\bLLMs?\b",
    "security": r"secur\w*|cyber\w*|appsec",
    "low-level": r"low[\s-]?level|embedded|firmware|systems programming|binary|kernel",
    "systems": r"systems engineer\w*|low[\s-]?level",
    "fintech": r"fintech|financ\w*|trading|bank\w*|lending|payments?|invest\w*",
    "automation": r"automat\w*|internal tool\w*|tooling|workflow\w*",
    "mobile": r"mobile|android|\biOS\b|react native",
}


@dataclass
class RoleType:
    label: str
    projects: list[str]                 # project names in the guide's order
    pattern: re.Pattern | None = None


@dataclass
class Guide:
    raw: str = ""
    sections: dict[str, str] = field(default_factory=dict)
    role_types: list[RoleType] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)          # "Do not use ..." lines
    banned_openers: list[str] = field(default_factory=lambda: list(DEFAULT_BANNED_OPENERS))
    max_summary_sentences: int = DEFAULT_SUMMARY_SENTENCES

    def section(self, name: str) -> str:
        for k, v in self.sections.items():
            if k.lower().startswith(name.lower()):
                return v.strip()
        return ""

    def matching_roles(self, title: str, description: str) -> list[tuple[RoleType, int]]:
        """Role types this job looks like, with a strength (title hits count 3, description hits 1)."""
        out = []
        for rt in self.role_types:
            if not rt.pattern:
                continue
            strength = 3 * len(rt.pattern.findall(title or "")) + min(3, len(rt.pattern.findall(description or "")))
            if strength:
                out.append((rt, strength))
        return sorted(out, key=lambda t: -t[1])


def _role_pattern(label: str) -> re.Pattern | None:
    low = label.lower()
    parts = [rx for key, rx in _ROLE_HINTS.items() if key in low]
    return re.compile("|".join(f"(?:{p})" for p in parts), re.I) if parts else None


def _project_names(text: str) -> list[str]:
    """'School Portal (500+ users, ...), Lending App, Notes Tool.' -> names."""
    text = re.sub(r"\([^)]*\)", "", text)                   # drop parenthetical notes
    text = re.sub(r"\b(plus|or|and|first|second|for data handling)\b", ",", text, flags=re.I)
    names = [n.strip(" .") for n in text.split(",")]
    return [n for n in names if len(n) > 2]


def parse(text: str) -> Guide:
    g = Guide(raw=text)
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    g.sections = {parts[i].strip(): parts[i + 1] for i in range(1, len(parts), 2)}

    picks = g.section("Which projects to pick")
    for line in re.findall(r"^- (.+)$", picks, flags=re.M):
        if line.lower().startswith(("do not", "don't", "never")):
            g.avoid.append(line)
            continue
        label, sep, rest = line.partition(":")
        if sep:
            g.role_types.append(RoleType(label.strip(), _project_names(rest), _role_pattern(label)))

    style = g.section("Bullet style")
    m = re.search(r"never open with[^:]*:\s*(.+)", style, flags=re.I)
    if m:
        found = re.findall(r'"([^"]+)"', m.group(1))
        if found:
            g.banned_openers = found
    m = re.search(r"maximum\s+(\d+)\s+sentences", g.section("Summary"), flags=re.I)
    if m:
        g.max_summary_sentences = int(m.group(1))
    return g


def load(path: Path = GUIDE_PATH) -> Guide:
    return parse(path.read_text()) if path.exists() else Guide()
