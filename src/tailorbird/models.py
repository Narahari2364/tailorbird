"""Shared data types for discovery sources."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RawJob:
    source: str
    company: str
    title: str
    url: str
    external_id: str | None = None
    ats: str | None = None
    location: str | None = None
    posted_date: str | None = None      # ISO 8601
    deadline: str | None = None         # ISO 8601
    application_method: str | None = None
    easy_apply: bool = False
    description: str = ""
    # Source-specific structured fields (e.g. work term, job type, visa sponsorship).
    # Used by the filters; not stored as description text.
    structured: dict = field(default_factory=dict)


@dataclass
class SourceResult:
    name: str
    jobs: list[RawJob] = field(default_factory=list)
    seen: int = 0                        # postings looked at (incl. already-known ones)
    already_known: int = 0
    messages: list[str] = field(default_factory=list)
    ok: bool = True
    # Facts learned about already-known jobs: {(source, external_id): {structured field: value}}
    updates: dict = field(default_factory=dict)


class SourceError(Exception):
    """A source could not run (e.g. login needed). Logged; other sources continue."""


def _norm(s: str) -> str:
    import re
    s = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company)\b\.?", " ", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def title_key(company: str, title: str) -> tuple[str, str]:
    """Same company + same title on two sources counts as the same posting."""
    return (_norm(company), _norm(title))


@dataclass
class Known:
    """What the database already has, so sources can skip known postings cheaply."""
    urls: set[str] = field(default_factory=set)
    ids: set[tuple[str, str]] = field(default_factory=set)   # (source, external_id)
    titles: set[tuple[str, str]] = field(default_factory=set)  # (company, title), normalized: cross-source dupes

    def has_title(self, company: str | None, title: str | None) -> bool:
        return bool(company and title) and title_key(company, title) in self.titles

    def has(self, source: str, url: str | None = None, external_id: str | None = None) -> bool:
        return (url is not None and url in self.urls) or (
            external_id is not None and (source, str(external_id)) in self.ids)
