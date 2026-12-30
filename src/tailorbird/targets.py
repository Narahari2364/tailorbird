"""Your search settings, from config/targets.json (with safe defaults when a key is missing).

    year                    the internship / co-op year you target (e.g. 2027)
    terms                   seasons you want, in priority order: [{"season": "spring", "label": "..."}]
    excluded_seasons        seasons that are out of scope (e.g. "fall" when you graduate in December)
    graduation              your graduation month, "YYYY-MM"
    skip_rules              which eligibility walls skip a posting (see filters.py)
    work_authorization_note the note shown when a posting asks for US work authorization
    timezone                for day grouping in the review app
    daily_target / daily_minimum / min_fit / min_good_fit / min_matched_keywords
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from tailorbird.config import CONFIG_DIR

DEFAULTS = {
    "year": 2027,
    "terms": [{"season": "spring", "label": "Spring 2027 co-ops"},
              {"season": "summer", "label": "Summer 2027 internships"}],
    "excluded_seasons": ["fall"],
    "graduation": "2027-12",
    "skip_rules": ["citizenship", "clearance", "itar", "masters_phd", "veteran_only", "no_sponsorship",
                   "defense_employers"],
    "work_authorization_note": "Requires US work authorization; confirm you qualify on the application",
    "timezone": "America/New_York",
    "daily_target": 30,
    "daily_minimum": 25,
    "min_fit": 80,
    "min_good_fit": 70,
    "min_matched_keywords": 6,
}
ALL_SKIP_RULES = set(DEFAULTS["skip_rules"])
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@lru_cache(maxsize=None)
def load(path: str | None = None) -> dict:
    p = Path(path or os.environ.get("TAILORBIRD_TARGETS_PATH") or CONFIG_DIR / "targets.json")
    data = {}
    if p.exists():
        data = {k: v for k, v in json.loads(p.read_text()).items() if not k.startswith("_")}
    cfg = {**DEFAULTS, **data}
    unknown = set(cfg["skip_rules"]) - ALL_SKIP_RULES
    if unknown:
        raise ValueError(f"config/targets.json: unknown skip_rules {sorted(unknown)}")
    return cfg


def year() -> int:
    return int(load()["year"])


def seasons() -> list[str]:
    """Wanted seasons, highest priority first."""
    return [t["season"].lower() for t in load()["terms"]]


def term_labels() -> list[str]:
    """Labels for the review app's term groups, plus "Term unknown"."""
    return [t["label"] for t in load()["terms"]] + ["Term unknown"]


def excluded_seasons() -> list[str]:
    return [s.lower() for s in load()["excluded_seasons"]]


def graduation() -> tuple[int, int]:
    y, m = load()["graduation"].split("-")
    return int(y), int(m)


def graduation_label() -> str:
    y, m = graduation()
    return f"{_MONTHS[m - 1]} {y}"


def rule_on(name: str) -> bool:
    return name in load()["skip_rules"]


def season_label(season: str) -> str:
    """'Spring 2027', for terms written into structured fields ("2027 - Spring")."""
    return f"{season.title()} {year()}"


SOURCE_DEFAULTS = {"enabled": ["simplify", "hiringcafe", "boards"], "per_run_limit": 150, "boards_per_run": 300,
                   "render_per_run": 60,
                   "simplify_data_url": "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/"
                                        ".github/scripts/listings.json"}


@lru_cache(maxsize=None)
def sources() -> dict:
    """config/sources.json: which public sources run, and how much each run reads."""
    p = CONFIG_DIR / "sources.json"
    data = {k: v for k, v in json.loads(p.read_text()).items() if not k.startswith("_")} if p.exists() else {}
    return {**SOURCE_DEFAULTS, **data}


def now():
    """The current time in your configured time zone (naive, so it reads like a local timestamp).
    Every timestamp Tailorbird writes uses this, so days line up with the review app on any computer."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(load()["timezone"])).replace(tzinfo=None)


def today():
    return now().date()
