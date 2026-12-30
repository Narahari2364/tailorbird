"""Target and eligibility filters (rule-based, no LLM).

What counts as in scope comes from config/targets.json: the year and seasons you want, the seasons that are
out of scope, your graduation month, and which eligibility walls skip a posting (citizenship, clearance,
ITAR/export control, Master's/PhD only, veteran-only, no sponsorship, defense employers). Clear disqualifiers
are skipped; unclear wording is flagged "review" instead of skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tailorbird import targets

# ---------------------------------------------------------------- target ----

_INTERN = re.compile(r"\b(intern|interns|internship|internships|co-?op|co op|coop)\b", re.I)

# Title words that on their own place a role in scope. A bare "engineer" is not enough.
_FIELD = re.compile(
    r"\b(software|developer|programmer|programming|data|machine learning|ML|AI|artificial intelligence|"
    r"analytics|full[- ]?stack|back[- ]?end|front[- ]?end|web|mobile app|cloud|devops|SRE|"
    r"site reliability|deep learning|NLP|LLM|business intelligence|BI|quantitative developer|"
    r"computer science|computer vision|image processing|algorithms?|database|SQL|python|java|app developer|"
    r"iOS|android)\b",
    re.I,
)
# Out of scope unless the title is also clearly software/data.
_OFF_FIELD = re.compile(
    r"\b(mechanical|electrical|civil|chemical|biomedical|hardware|manufacturing|"
    r"process engineer|quality|reliability|test engineer\w*|sales|marketing(?! analytics)|accounting|"
    r"human resources|recruit\w*|legal|nurs\w*|clinical|construction|supply chain(?! analytics)|"
    r"structural|environmental|industrial|packaging|facilities|materials|"
    r"designer|photonic\w*|optic\w*|opto\w*|power(?!\s*bi)|RF|ASIC|physical design|layout|semiconductor|"
    r"MBA|program manager|project manager|process improvement)\b",
    re.I,
)
_SOFT_OR_DATA = re.compile(r"\b(software|data|machine learning|ML|AI|analytics|developer)\b", re.I)
# Security engineering / application security / security software: in scope, flagged "security".
_SECURITY = re.compile(
    r"\b(security engineer\w*|application security|app ?sec|product security|software security|"
    r"security software|devsecops|detection engineer\w*|"
    r"(?:cyber ?security|security)\s+(?:software\s+)?(?:developer|engineer\w*|research engineer))\b", re.I)
# IT support / help desk / general IT operations: out of scope.
# Any security word in the title: flagged "security" when the role otherwise passes as software or data.
_SECURITY_WORD = re.compile(r"\b(cyber[ -]?security|security)\b", re.I)


def excluded_term_skip(season: str) -> str:
    return (f"Wrong term ({season.title()} {targets.year()}; out of scope in config/targets.json, "
            f"graduating {targets.graduation_label()})")
_GENERAL_IT = re.compile(
    r"\b(IT support|help ?desk|service desk|desktop support|technical support|tech support|end[- ]user support|"
    r"IT operations|IT technician|IT specialist|IT administrator|system administrator|"
    r"(?-i:IT)|information technology)\b", re.I)

_MONTHS = ("jan feb mar apr may jun jul aug sep oct nov dec").split()
_TERM = re.compile(r"\b(spring|summer|fall|autumn|winter)\s*(?:term|semester|session)?\s*'?(20\d\d|\d\d)\b", re.I)


@dataclass
class FilterResult:
    keep: bool
    skip_reason: str | None = None
    eligibility_status: str = "eligible"   # eligible | ineligible | review
    eligibility_reason: str | None = None
    flags: list[str] = field(default_factory=list)


def _year(y: str) -> int:
    y = int(y)
    return y + 2000 if y < 100 else y


def _terms(text: str) -> set[tuple[str, int]]:
    out = set()
    for season, year in _TERM.findall(text):
        season = season.lower().replace("autumn", "fall")
        out.add((season, _year(year)))
    return out


# Broad concepts that show up in company boilerplate; they don't prove the role itself is technical.
_CONCEPTS = {
    "Machine Learning", "Deep Learning", "Algorithms", "Data Structures", "Debugging", "Monitoring", "Statistics",
    "Data Visualization", "Agile", "SDLC", "Microsoft Excel", "Design Patterns", "Object-Oriented Design",
    "Generative AI", "Agentic AI", "Neural Networks", "Computer Vision", "NLP", "Distributed Systems",
    "System Design", "A/B Testing", "Data Quality", "Automated Testing", "Anomaly Detection",
    "LLM API Integration", "Prompt Engineering", "Embeddings", "GitHub Copilot",
}
MIN_CONCRETE_FOR_VAGUE_TITLE = 3
_matcher = None


def concrete_tech(description: str) -> list[str]:
    """Concrete tools/languages in a description (not broad concepts)."""
    global _matcher
    if _matcher is None:
        from tailorbird.keywords import KeywordMatcher
        _matcher = KeywordMatcher(skills={"can_defend": [], "learning": []})
    return [k for k in _matcher.extract(description or "") if k not in _CONCEPTS]


def _structured_term(term: str) -> tuple[str, int] | None:
    m = re.search(r"(20\d\d)\s*-\s*(spring|summer|fall|winter)", term or "", re.I)
    if m:
        return (m.group(2).lower(), int(m.group(1)))
    m = re.search(r"\b(20\d\d)\b", term or "")
    return ("unspecified", int(m.group(1))) if m else None


def check_target(title: str, description: str, term: str | None = None,
                 job_type: str | None = None) -> FilterResult:
    """term / job_type: structured values from the source when it has them (e.g. "2027 - Spring", "Co-op")."""
    title = title or ""
    text = f"{title}\n{description or ''}"
    flags = []

    typed_intern = bool(job_type and re.search(r"intern|co-?op", job_type, re.I))
    if not typed_intern and not _INTERN.search(title) and not _INTERN.search((description or "")[:1500]):
        return FilterResult(False, "Not an internship or co-op")

    security = bool(_SECURITY.search(title))
    if security:
        flags.append("security")
    elif _GENERAL_IT.search(title) and not _SOFT_OR_DATA.search(title):
        return FilterResult(False, f"General IT / IT support ({_GENERAL_IT.search(title).group(0)})")

    if not security and _OFF_FIELD.search(title) and not _SOFT_OR_DATA.search(title):
        return FilterResult(False, f"Out-of-scope field ({_OFF_FIELD.search(title).group(0)})")
    if not security and not _FIELD.search(title):
        tools = concrete_tech(description)
        if not tools:
            return FilterResult(False, "Not software, data, AI/ML, or analytics")
        if len(tools) < MIN_CONCRETE_FOR_VAGUE_TITLE:
            flags.append(f"Field unclear: vague title and only {len(tools)} tool(s) named "
                         f"({', '.join(tools)}); check the role")
        else:
            flags.append(f"Vague title; field inferred from tools in the description ({', '.join(tools[:5])})")

    yr, excluded = targets.year(), set(targets.excluded_seasons())
    st = _structured_term(term) if term else None
    if st:
        season, year = st
        if year != yr:
            return FilterResult(False, f"Wrong term ({term})")
        if season in excluded:
            return FilterResult(False, excluded_term_skip(season))
        return _kept(title, flags)

    terms = _terms(text)
    good = {t for t in terms if t[1] == yr and t[0] in ("spring", "summer", "fall", "winter")}
    if terms and not good:
        shown = ", ".join(f"{s.title()} {y}" for s, y in sorted(terms, key=lambda t: (t[1], t[0])))
        return FilterResult(False, f"Wrong term ({shown})")
    if good and all(t[0] in excluded for t in good):
        return FilterResult(False, excluded_term_skip(sorted(good)[0][0]))
    if not terms:
        years = {int(y) for y in re.findall(r"\b(20\d\d)\b", text)}
        if yr in years:
            pass
        elif years and max(years) < yr:
            # mentions only earlier years, e.g. "start date: June 2026" when you target 2027
            if re.search(rf"\b(start|begin|summer|internship)[^.\n]{{0,40}}\b{yr - 1}\b", text, re.I):
                return FilterResult(False, f"Wrong term ({yr - 1} start)")
            flags.append("Term not stated")
        else:
            flags.append("Term not stated")
    return _kept(title, flags)


def _kept(title: str, flags: list[str]) -> FilterResult:
    """The role passed as software/data/AI/analytics: add the "security" flag if the title names security."""
    if "security" not in flags and _SECURITY_WORD.search(title):
        flags.insert(0, "security")
    return FilterResult(True, flags=flags)


# ----------------------------------------------------------- eligibility ----

# (config/targets.json skip_rules name, skip reason, pattern)
_SKIP_RULES: list[tuple[str, str, re.Pattern]] = [
    ("citizenship", "Requires US citizenship", re.compile(
        r"(must|required to|need to|requires?)\s+(?:be\s+)?(?:a\s+)?(?:U\.?S\.?|United States)\s+citizens?(?:hip)?"
        r"|(?:U\.?S\.?|United States)\s+citizenship\s+(?:is\s+)?(?:required|is a requirement|needed)"
        r"|citizenship[^.\n]{0,40}\brequired\b[^.\n]{0,40}(?:U\.?S\.?|United States)"
        r"|(?:open|available)\s+(?:only\s+)?to\s+(?:U\.?S\.?|United States)\s+citizens"
        r"|(?:U\.?S\.?|United States)\s+citizens?\s+only"
        r"|(?:U\.?S\.?|United States)\s+citizens?\s+or\s+(?:lawful\s+)?permanent\s+residents?"
        r"|(?:green card|permanent resident)\s+(?:holders?\s+)?(?:only|required)",
        re.I)),
    ("clearance", "Requires security clearance", re.compile(
        r"security clearance|secret clearance|top secret|\bTS/SCI\b|clearance (?:is )?required"
        r"|(?:obtain|maintain|eligib\w+ for)\s+(?:a\s+)?(?:U\.?S\.?\s+)?(?:government\s+)?clearance"
        r"|active clearance|DoD clearance|public trust clearance",
        re.I)),
    ("itar", "ITAR / export control", re.compile(
        r"\bITAR\b|export[- ]control|export administration regulations|\bEAR\b(?=[^.\n]{0,60}export)"
        r"|(?:U\.?S\.?|United States)\s+persons?\b(?=[^.\n]{0,80}(?:22 CFR|ITAR|export|defined))"
        r"|must (?:qualify as|be) a (?:U\.?S\.?|United States) person",
        re.I)),
    ("masters_phd", "Requires a Master's or PhD", re.compile(
        r"(?:master[’']?s|M\.S\.|MS|Ph\.?D\.?|doctoral|graduate)\s+(?:degree\s+)?(?:students?|candidates?)\s+only"
        r"|(?:only|exclusively)\s+(?:open\s+)?(?:to|for)\s+(?:current\s+)?(?:master[’']?s|Ph\.?D\.?|doctoral|graduate)"
        r"\s+(?:degree\s+)?(?:students?|candidates?)"
        r"|(?:must|required to)\s+be\s+(?:currently\s+)?(?:enrolled\s+in|pursuing)\s+an?\s+(?:master[’']?s|Ph\.?D|doctoral)"
        r"|currently\s+(?:enrolled\s+in|pursuing)\s+an?\s+(?:master[’']?s|Ph\.?D\.?|doctoral)\s+(?:degree|program)?"
        r"(?![^.\n]{0,30}\b(?:or|and)\s+(?:bachelor|undergraduate|BS\b|B\.S))"
        r"|(?<!or )(?<!and )(?<!/)(?:master[’']?s|Ph\.?D\.?|doctoral)\s+(?:degree\s+)?(?:is\s+)?required",
        re.I)),
    ("veteran_only", "Veteran-only program", re.compile(
        r"(?:open|available)\s+(?:only\s+)?to\s+(?:transitioning\s+)?(?:military\s+)?veterans(?:\s+only)?\b(?!\s+and)"
        r"|\bveterans?\s+only\b|must\s+be\s+an?\s+(?:U\.?S\.?\s+)?(?:military\s+)?veteran"
        r"|\bSkillBridge\b|exclusively\s+for\s+(?:military\s+)?veterans",
        re.I)),
    ("no_sponsorship", "No visa sponsorship", re.compile(
        r"(?:no|not|unable to|cannot|can ?not|will not|won't|does not|do not|isn't|is not|are not)\s+"
        r"(?:\w+\s+){0,3}(?:provide|offer|able to|willing to|eligible for)?\s*(?:\w+\s+){0,2}"
        r"(?:visa\s+|immigration\s+|employment\s+)?sponsor(?:ship|ing)?\b"
        r"|sponsorship\s+(?:is\s+|will\s+)?(?:not\s+(?:be\s+)?(?:available|provided|offered|considered))"
        r"|without\s+(?:the\s+)?(?:need\s+for\s+|requiring\s+)?(?:current\s+or\s+future\s+|now\s+or\s+in\s+the\s+future\s+)?"
        r"(?:\w+\s+){0,2}sponsorship"
        r"|(?:now or in the future|current or future)[^.\n]{0,40}sponsorship[^.\n]{0,40}(?:not|ineligible)"
        r"|(?:do not|does not|don't)\s+(?:currently\s+)?(?:offer|provide)\s+(?:H-?1B|work visa)",
        re.I)),
]

_POSITIVE = re.compile(
    r"\b(CPT|OPT|F-?1|curricular practical training|international students? (?:are )?(?:welcome|encouraged|eligible))\b"
    r"|(?<![\w])(?<!not )(?<!un)(?:will|can|do|does|able to)\s+(?:(?!not\b|never\b)\w+\s+){0,2}sponsor(?!ship\s+is\s+not)"
    r"|sponsorship\s+(?:is\s+)?available",
    re.I,
)
# Plain "authorized to work in the US": passes with a note (config: work_authorization_note), since many
# students on a visa are authorized for internships (e.g. CPT). "Unrestricted" authorization usually
# excludes visa holders, so that is unclear.
_AUTHORIZED = re.compile(
    r"(?:must|required to|need to|should)\s+be\s+(?:legally\s+)?(?:authorized|eligible)\s+to\s+work\s+in\s+the\s+(?:U\.?S\.?|United States)"
    r"|work authorization (?:is )?required"
    r"|(?:legally\s+)?authorized to work in the (?:U\.?S\.?|United States)",
    re.I)
def authorized_note() -> str:
    return targets.load()["work_authorization_note"]
_UNCLEAR = [
    ("Unrestricted work authorization required; check the wording", re.compile(
        r"unrestricted (?:\w+\s+){0,2}(?:work\s+)?authori[sz]ation|without restriction", re.I)),
    ("Sponsorship mentioned; check the wording", re.compile(r"sponsor", re.I)),
]
# "sponsor" in senses that have nothing to do with visas (stock listings, events, internal project owners).
_NON_VISA_SPONSOR = re.compile(
    r"sponsor(?:ed|s|ing)?\s+(?:(?:level\s+\w+|unsponsored)\s+)?(?:American\s+Depositary|ADR)\b[^.\n]*"
    r"|(?:event|corporate|title|executive|project|business|community)\s+sponsors?\b",
    re.I)

_DATE = re.compile(
    r"(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*)?(?:'|20)(\d\d)\b", re.I)
_GRAD_SENT = re.compile(r"[^.\n]*\b(graduat\w*|class of|degree (?:completion|conferral))\b[^.\n]*", re.I)


def _dates(sentence: str) -> list[tuple[int, int | None]]:
    out = []
    for mon, yy in _DATE.findall(sentence):
        month = _MONTHS.index(mon.lower()[:3]) + 1 if mon else None
        out.append((2000 + int(yy), month))
    return out


def _grad_check(text: str) -> tuple[str, str] | None:
    """Return (status, reason) if a graduation window is stated, else None."""
    grad, label = targets.graduation(), targets.graduation_label()
    for m in _GRAD_SENT.finditer(text):
        sent = m.group(0)
        dates = _dates(sent)
        if not dates:
            continue
        years = sorted({y for y, _ in dates})
        if any(y < 2024 or y > 2032 for y in years):
            continue
        rng = re.search(r"between|from|\bto\b|through|-|–", sent, re.I)
        if len(dates) >= 2 and rng:
            lo, hi = min(dates, key=lambda d: (d[0], d[1] or 1)), max(dates, key=lambda d: (d[0], d[1] or 12))
            lo_k, hi_k = (lo[0], lo[1] or 1), (hi[0], hi[1] or 12)
            if lo_k <= grad <= hi_k:
                return ("eligible", None)
            return ("ineligible", f"Graduation window excludes {label}: \"{sent.strip()[:140]}\"")
        if len(years) == 1:
            y, mo = dates[0]
            if re.search(r"\b(by|before|no later than|prior to)\b", sent, re.I):
                if (y, mo or 12) >= grad:
                    return ("eligible", None)
                return ("ineligible", f"Graduation window excludes {label}: \"{sent.strip()[:140]}\"")
            if y == grad[0]:
                return ("eligible", None)
            # A single year other than your graduation year ("2028 graduate", "class of 2026") excludes you.
            return ("ineligible", f"Graduation window excludes {label}: \"{sent.strip()[:140]}\"")
        return ("review", f"Graduation window unclear: \"{sent.strip()[:140]}\"")
    return None


def _defense_companies() -> list[str]:
    import json
    from tailorbird.config import CONFIG_DIR
    path = CONFIG_DIR / "defense_companies.json"
    try:
        return json.loads(path.read_text()).get("always_citizenship", [])
    except (OSError, ValueError):
        return []


DEFENSE_COMPANIES: list[str] | None = None


def defense_company(company: str | None) -> str | None:
    """The config/defense_companies.json entry this employer matches, if any."""
    global DEFENSE_COMPANIES
    if DEFENSE_COMPANIES is None:
        DEFENSE_COMPANIES = _defense_companies()
    for name in DEFENSE_COMPANIES:
        if company and re.search(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", company, re.I):
            return name
    return None


# Titles aimed only at graduate students, e.g. "PhD Intern", "(MS or PhD)", "Internship - Master's".
_GRAD_ONLY_TITLE = re.compile(r"\bPh\.?\s?D\b|\bdoctoral\b|\bmaster[’']?s\b|\bM\.?S\.?\s+(?:or|/)\s+Ph\.?D|\bMBA\b", re.I)
_UNDERGRAD_TITLE = re.compile(r"\bbachelor[’']?s?\b|\bundergrad\w*|\bB\.?S\.?\b(?!\s*(?:or|/)\s*M)|\bBS/MS\b", re.I)


def check_eligibility(title: str, description: str, company: str | None = None) -> FilterResult:
    text = f"{title or ''}\n{description or ''}"
    hit = defense_company(company) if targets.rule_on("defense_employers") else None
    if hit:
        return FilterResult(False, "Defense employer that requires US citizenship", "ineligible",
                            f"Defense employer that requires US citizenship ({hit}; config/defense_companies.json)")
    m = _GRAD_ONLY_TITLE.search(title or "") if targets.rule_on("masters_phd") else None
    if m and not _UNDERGRAD_TITLE.search(title or ""):
        return FilterResult(False, "Requires a Master's or PhD", "ineligible",
                            f"Requires a Master's or PhD: title says \"{m.group(0)}\"")
    for rule, reason, pat in _SKIP_RULES:
        if not targets.rule_on(rule):
            continue
        m = pat.search(text)
        if m:
            # "will not require sponsorship" style statements about the candidate are still a skip,
            # but an explicit positive (e.g. "we sponsor F-1 CPT") next to a sponsorship hit means review.
            if reason == "No visa sponsorship" and _POSITIVE.search(text):
                return FilterResult(True, eligibility_status="review",
                                    eligibility_reason=f"Mixed sponsorship wording: \"{m.group(0)[:120]}\"")
            return FilterResult(False, reason, "ineligible", f"{reason}: \"{m.group(0)[:120]}\"")

    grad = _grad_check(text)
    if grad and grad[0] == "ineligible":
        return FilterResult(False, f"Graduation window excludes {targets.graduation_label()}", "ineligible", grad[1])

    if _POSITIVE.search(text):
        return FilterResult(True, eligibility_status="eligible",
                            eligibility_reason="Mentions CPT/OPT/F-1 or sponsorship available")
    if grad and grad[0] == "review":
        return FilterResult(True, eligibility_status="review", eligibility_reason=grad[1])
    unclear_text = _NON_VISA_SPONSOR.sub(" ", text)
    for reason, pat in _UNCLEAR:
        m = pat.search(unclear_text)
        if m:
            return FilterResult(True, eligibility_status="review",
                                eligibility_reason=f"{reason}: \"{m.group(0)[:120]}\"")
    m = _AUTHORIZED.search(text)
    if m:
        return FilterResult(True, eligibility_status="eligible",
                            eligibility_reason=f"US work authorization required: \"{m.group(0)[:120]}\"",
                            flags=[authorized_note()])
    return FilterResult(True)


# ------------------------------------------------- structured eligibility ----

_NEG = re.compile(r"^\s*(no|not|none|will not|won't|unable|cannot|does not|do not)\b", re.I)
_YES = re.compile(r"^\s*(yes|will|can|available|open)\b", re.I)
_CITIZEN_ONLY = re.compile(r"citizen|permanent resident|green card", re.I)
_VISA_OK = re.compile(r"visa|F-?1|CPT|OPT|international|sponsor|any", re.I)


def check_structured(fields: dict | None) -> FilterResult | None:
    """Eligibility from a source's structured fields (visa sponsorship, OPT/CPT, work authorization), when a
    source provides them."""
    if not fields:
        return None
    flags: list[str] = []
    src = fields.get("_label") or "Source"
    positive = None

    visa = fields.get("visa_sponsorship")
    if visa and targets.rule_on("no_sponsorship"):
        if _NEG.search(visa):
            return FilterResult(False, "No visa sponsorship", "ineligible", f"{src} visa sponsorship field: {visa}")
        if _YES.search(visa):
            positive = f"{src} visa sponsorship field: {visa}"
        else:
            return FilterResult(True, eligibility_status="review",
                                eligibility_reason=f"{src} visa sponsorship field unclear: {visa}")

    auth = fields.get("work_authorization")
    if auth:
        if _CITIZEN_ONLY.search(auth) and not _VISA_OK.search(auth) and targets.rule_on("citizenship"):
            return FilterResult(False, "Requires US citizenship", "ineligible",
                                f"{src} work authorization field: {auth}")
        flags.append(f"{src} work authorization field: {auth}")

    opt = fields.get("opt_cpt")
    if opt:
        if _NEG.search(opt):
            return FilterResult(True, eligibility_status="review",
                                eligibility_reason=f"{src} OPT/CPT field says {opt}; check whether you need it",
                                flags=flags)
        if _YES.search(opt):
            positive = positive or f"{src} OPT/CPT field: {opt}"

    if fields.get("graduation_date"):
        flags.append(f"{src} graduation date field: {fields['graduation_date']}; check it fits {targets.graduation_label()}")
    return FilterResult(True, eligibility_status="eligible", eligibility_reason=positive, flags=flags)
