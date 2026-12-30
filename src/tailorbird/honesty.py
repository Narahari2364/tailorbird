"""Reject resume text that says more than profile/facts.md does.

A rewritten bullet is checked against the facts.md section it came from (its project or job), so a
number or tool from one project can't drift into another. Checks:
  - numbers: every number in the bullet must appear in the source section
  - tools: every technical keyword in the bullet must appear in the source section, and must be in
    skills.json can_defend (learning keywords belong on the Learning line only; gaps never appear)
  - claims: words that add scope or impact (led, managed, users, revenue, reduced, scaled, ...)
    must appear in the source section
  - style: no em or en dashes, no double spaces, ends with a period, short enough for two lines
This is a safety net, not proof: read every tailored resume before you use it.
"""

from __future__ import annotations

import re

from tailorbird.keywords import KeywordMatcher

MAX_BULLET_CHARS = 200

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SPELLED = re.compile(r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozens?|hundreds?|"
                      r"thousands?|millions?|billions?|double[sd]?|triple[sd]?|halved)\b", re.I)

# Words that add scope, seniority or impact. Each must have the same stem in the source section.
CLAIM_STEMS = [
    "led", "lead", "manag", "mentor", "supervis", "direct", "head", "own", "architect", "found", "launch",
    "scal", "user", "customer", "client", "revenue", "sales", "profit", "cost", "saving", "sav",
    "reduc", "cut", "increas", "improv", "boost", "accelerat", "optimiz", "faster", "latency", "performance",
    "production", "deploy", "ship", "award", "won", "winner", "publish", "patent", "team", "cross-functional",
    "stakeholder", "enterprise", "company-wide", "organization", "percent", "independent", "sole", "first",
    "secur", "real-time", "autonomous", "end-to-end", "million", "thousand",
]
_CLAIM = re.compile(r"\b(" + "|".join(re.escape(s) for s in CLAIM_STEMS) + r")[\w-]*", re.I)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def check_text(text: str, source: str, matcher: KeywordMatcher, *, bullet: bool = True) -> list[str]:
    """Problems with `text` given the facts it must stay within (`source`). Empty list = passes."""
    problems = []
    src_low = source.lower()

    extra_numbers = sorted(_numbers(text) - _numbers(source))
    if extra_numbers:
        problems.append(f"number not in facts: {', '.join(extra_numbers)}")
    for m in _SPELLED.finditer(text):
        if m.group(0).lower() not in src_low:
            problems.append(f"spelled-out quantity not in facts: {m.group(0)}")

    src_tools = set(matcher.extract(source))
    for kw in matcher.extract(text):
        if kw in matcher.learning:
            problems.append(f"learning skill outside the Learning line: {kw}")
        elif kw not in matcher.can_defend:
            problems.append(f"tool not in can_defend: {kw}")
        elif kw not in src_tools:
            problems.append(f"tool not in this section of facts: {kw}")

    seen = set()
    for m in _CLAIM.finditer(text):
        stem = m.group(1).lower()
        if stem in seen:
            continue
        seen.add(stem)
        if not re.search(r"\b" + re.escape(stem), src_low):
            problems.append(f"claim not in facts: '{m.group(0)}'")

    if "—" in text or "–" in text:
        problems.append("contains an em or en dash")
    if "  " in text:
        problems.append("contains a double space")
    if bullet:
        if not text.rstrip().endswith("."):
            problems.append("does not end with a period")
        if len(text) > MAX_BULLET_CHARS:
            problems.append(f"too long ({len(text)} > {MAX_BULLET_CHARS} characters)")
    return problems


# --------------------------------------------------------------------------- style rules from the resume guide

# Past-tense verbs that don't end in "-ed".
_IRREGULAR_VERBS = {"built", "wrote", "made", "ran", "led", "won", "drove", "grew", "set", "cut", "took", "kept",
                    "held", "rebuilt", "rewrote", "taught", "brought", "sped", "spun", "began", "found", "chose",
                    "shipped", "put", "laid", "split", "sold", "met", "lent", "sent", "spent", "dealt"}


def _opener_regex(phrase: str) -> re.Pattern:
    """'For the X project' -> /^For the\\b/ (X is a placeholder); 'Worked on' -> /^Worked on\\b/."""
    words = phrase.split()
    if "X" in words:
        words = words[:words.index("X")]
    return re.compile(r"^\s*" + r"\s+".join(re.escape(w) for w in words) + r"\b", re.I)


def check_opener(text: str, banned: list[str]) -> list[str]:
    problems = []
    for phrase in banned:
        if _opener_regex(phrase).search(text):
            problems.append(f"banned opener: '{phrase}'")
    first = re.match(r"\s*([A-Za-z-]+)(?:\s+([A-Za-z-]+))?", text)
    word = first.group(1).lower() if first else ""
    if word.endswith("ly") and first.group(2):          # "Independently architected ..."
        word = first.group(2).lower()
    if not problems and word != "to" and not word.endswith("ed") and word not in _IRREGULAR_VERBS:
        problems.append(f"does not start with an action verb or a goal clause ('{first.group(1) if first else ''}')")
    return problems


def check_bullet(text: str, source: str, matcher: KeywordMatcher, banned: list[str]) -> list[str]:
    return check_text(text, source, matcher) + check_opener(text, banned)


def sentences(text: str) -> list[str]:
    # split after . ! ? followed by space + capital letter (so "4.5s" and "$0.01" don't split)
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip()) if s]


MAX_SUMMARY_CHARS = 480        # about 4 lines on the page; longer summaries push the resume to 2 pages


def check_summary(text: str, facts_raw: str, matcher: KeywordMatcher, max_sentences: int,
                  project_names: list[str]) -> list[str]:
    problems = check_text(text, facts_raw, matcher, bullet=False)
    n = len(sentences(text))
    if n > max_sentences:
        problems.append(f"summary has {n} sentences (max {max_sentences})")
    if len(text) > MAX_SUMMARY_CHARS:
        problems.append(f"summary is {len(text)} characters (max {MAX_SUMMARY_CHARS}); shorten it")
    named = [p for p in project_names if p and p.lower() in text.lower()]
    if len(named) >= 2:
        problems.append(f"summary lists project names ({', '.join(named)})")
    return problems
