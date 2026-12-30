-- Tailorbird SQLite schema (version 1)
-- Status flow: new -> skipped | new -> tailored -> applied ("applied" = you tapped "Mark as applied")
-- Tailorbird never applies anywhere itself.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT NOT NULL,          -- simplify | hiringcafe | boards | manual
    external_id         TEXT,                   -- id on the source site
    company             TEXT NOT NULL,
    title               TEXT NOT NULL,
    url                 TEXT NOT NULL UNIQUE,
    ats                 TEXT CHECK (ats IN ('greenhouse','lever','ashby','workday','linkedin_only','other')),
    location            TEXT,
    posted_date         TEXT,                   -- ISO 8601 date
    deadline            TEXT,                   -- ISO 8601 date
    application_method  TEXT,                   -- e.g. "Company website"
    easy_apply          INTEGER NOT NULL DEFAULT 0,
    description         TEXT,
    eligibility_status  TEXT CHECK (eligibility_status IN ('eligible','ineligible','review')),
    eligibility_reason  TEXT,
    skip_reason         TEXT,                   -- why status = 'skipped'
    skipped_at          TEXT,                   -- local time you skipped it ("Not interested", "Drop")
    match_tier          TEXT,                   -- NULL = strong match, 'good' = fit 70-79 fill-up tier
    review_flags        TEXT,                   -- JSON array of things to double-check
    match_can_defend    REAL,                   -- % of posting keywords in can_defend (script)
    match_learning      REAL,                   -- % of posting keywords in learning (script)
    match_projected     REAL,                   -- can_defend + learning
    keyword_count       INTEGER,                -- technical keywords found (match % is unreliable when small)
    true_gaps           TEXT,                   -- JSON array of keywords
    structured_json     TEXT,                   -- source fields used by the filters (work term, ...)
    status              TEXT NOT NULL DEFAULT 'new'
                        CHECK (status IN ('new','skipped','tailored','applied')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS applications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id           INTEGER NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
    resume_path      TEXT,
    status           TEXT NOT NULL DEFAULT 'tailored' CHECK (status IN ('tailored','applied')),
    applied_at       TEXT,                      -- when you tapped "Mark as applied"
    notes            TEXT                       -- JSON: tailoring details (tailored_at, converter, coverage, ...)
);

CREATE INDEX IF NOT EXISTS idx_jobs_status  ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_rank    ON jobs(match_projected DESC, posted_date DESC);

PRAGMA user_version = 1;
