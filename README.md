# Tailorbird

[![tests](https://github.com/Narahari2364/tailorbird/actions/workflows/tests.yml/badge.svg)](https://github.com/Narahari2364/tailorbird/actions/workflows/tests.yml)

A personal internship and co-op finder that runs on your own computer. Every day it:

1. **finds** new roles on public job sources,
2. **checks** whether you're eligible (visa sponsorship, citizenship, clearance, export control, degree level, graduation date),
3. **scores** how well each role matches skills you can actually defend,
4. **tailors** a one-page resume for each strong match, using only facts you wrote down, and
5. **shows** them in a small phone-friendly review app, with the job link and the resume ready to download.

**You apply yourself.** Tailorbird never submits an application or fills in a form, anywhere.

<p>
  <img src="docs/screenshots/home.png" width="260" alt="New matches, grouped by day">
  <img src="docs/screenshots/job.png" width="260" alt="One role: match, gaps, resume, job link">
  <img src="docs/screenshots/history.png" width="260" alt="History: last 30 days">
</p>

<sub>Screenshots use the built-in demo data. Every company and person in them is fictional.</sub>

---

## Safety principles

These are built into the code, not just written here.

- **Never applies.** No submit code, no form filling, no clicking Apply. The app's only actions are *Mark as applied*, *Not interested* and *Drop*, and they just update your local database.
- **Never invents anything.** Each resume line must trace back to your own `profile/facts.md`. An honesty checker rejects any rewritten bullet that adds a number, tool or claim not found there, and the resume isn't built until every bullet passes.
- **Honest keywords.** Skills you can defend in an interview (`can_defend`) may appear in bullets. Skills you're still learning (`learning`) appear only on a "Learning" line. Anything else is a gap: it never goes on the resume, and it's added to a learn queue. Match % is computed by a script, never estimated.
- **Respects sites.** Uses public job lists only (the same ones each company's own careers page reads). Every request checks the host's `robots.txt` first and is skipped if it's disallowed. Requests are spaced out and capped per run. Shortened links are never followed. **linkedin.com is never accessed.**
- **Your data stays local.** The database, your profile, resumes and logs live on your computer and are git-ignored. The review app needs a password, and only listens on your own network.

## How it works

```mermaid
flowchart LR
    subgraph Sources["Public sources (read-only)"]
        S1[SimplifyJobs list]
        S2[HiringCafe]
        S3["Company boards<br/>Greenhouse · Lever · Ashby · Workday"]
        S4[Add a job<br/>you paste one]
    end
    Sources --> F["Eligibility filters<br/>sponsorship · citizenship · clearance<br/>ITAR · degree · graduation · term"]
    F -->|skipped, with reason| X[(Skipped)]
    F --> K["Keyword match + fit score<br/>vs your skills.json"]
    K -->|below threshold| X
    K --> T["Tailor resume<br/>claude -p rewrite → honesty check<br/>→ one-page PDF"]
    T --> A["Review app (phone)<br/>job link · resume · Mark as applied"]
    A --> Y((You apply<br/>on the employer's site))
```

A **daily run** (default 9:00) does all of this, then sends an optional phone push: *"X new roles ready."* If fewer than the daily minimum are ready, it runs again every 3 hours until 9 PM. From the 6 PM run, a lower "Good matches" tier (fit 70 to 79) may fill the remaining slots.

## Try the demo (no setup)

```bash
git clone https://github.com/Narahari2364/tailorbird.git
cd tailorbird
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -e .
.venv/bin/python -m tailorbird.review_app --demo
```

Open http://127.0.0.1:8765 and log in with `demo-password`. The demo uses fictional jobs from `demo/jobs.json`, and only listens on your own computer.

## Setup

### Requirements

| What | Why |
|---|---|
| **Python 3.11+** | everything |
| **Node.js 18+** | builds the resume `.docx` (the `docx` npm package) |
| **Microsoft Word** or **LibreOffice** | converts the resume to PDF. Word is tried first, LibreOffice is the fallback |
| **Claude Code** (`claude` CLI), signed in with a Claude subscription | rewrites bullets for each job, headless (`claude -p`). No API key is needed |
| macOS | for the built-in scheduler (launchd). On Linux, run the daily command from cron |

### Install

```bash
git clone https://github.com/Narahari2364/tailorbird.git
cd tailorbird
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -e .
npm install
.venv/bin/python -m playwright install chromium   # renders job pages that need JavaScript
```

### Add your profile

Copy each example file and fill it in. The copies are git-ignored.

```bash
cp profile/facts.example.md        profile/facts.md
cp profile/skills.example.json     profile/skills.json
cp profile/resume_base.example.json profile/resume_base.json
cp profile/resume_guide.example.md profile/resume_guide.md
cp profile/answers.example.json    profile/answers.json
cp .env.example .env && chmod 600 .env
```

| File | What goes in it |
|---|---|
| `profile/facts.md` | Your master CV: every true fact, project, number and date. **The only source for resume content.** |
| `profile/skills.json` | `can_defend` (skills you can discuss in an interview) and `learning`. Optional `skill_groups` and `concepts_line` change how skills are laid out. |
| `profile/resume_base.json` | Your base resume: contact line, summary, education, sections. |
| `profile/resume_guide.md` | Which projects to pick for which role type, bullet style, banned openers, summary rules. |
| `profile/answers.json` | Your standard answers, for your own reference. Tailorbird never fills in forms. |
| `.env` | Review app password and secret; optional ntfy topic and Gmail app password. |

Make sure `claude` works headless: `claude -p "say ok"` should print a reply.

### Configure your search

- **`config/targets.json`**: target year and terms in priority order, excluded seasons, your graduation month, which skip rules apply, your time zone, the daily target, and the fit and keyword thresholds.
- **`config/sources.json`**: which sources are on, and per-run limits.
- **`config/companies.json`**: company boards to read (`greenhouse`, `lever`, `ashby` or `workday`, with the board slug). Boards found through other sources are added automatically.
- **`config/defense_companies.json`**: employers that always require citizenship; skipped when the `defense_employers` rule is on.
- **`config/related_employers.json`**: groups of names for the same employer, used to hide duplicate postings.

### First run

```bash
.venv/bin/python -m tailorbird.daily dry-run        # shows what a run would do; changes nothing
.venv/bin/python -m tailorbird.daily run            # find, check, score, tailor
.venv/bin/python -m tailorbird.review_app           # open the printed address on your phone (same Wi-Fi)
```

### Schedule it (macOS)

```bash
.venv/bin/python -m tailorbird.daily schedule --at 09:00   # daily run + keep the review app running after restarts
.venv/bin/python -m tailorbird.daily status                # schedule, today's runs, "X of 30 ready"
.venv/bin/python -m tailorbird.daily pause                 # pause / resume without uninstalling
.venv/bin/python -m tailorbird.daily resume
.venv/bin/python -m tailorbird.daily unschedule
.venv/bin/python -m tailorbird.daily test-notify           # send a test push and email
```

To make sure a sleeping Mac wakes for the run (asks for your password once):

```bash
sudo pmset repeat wakeorpoweron MTWRFSU 08:55:00
```

If the Mac was off at run time, the run starts as soon as it's back on.

### Other commands

```bash
.venv/bin/python -m tailorbird.discover             # discovery only
.venv/bin/python -m tailorbird.reprocess            # re-check every open job after you change skills or rules
.venv/bin/python -m tailorbird.tailor --top 10      # tailor the 10 best open jobs now
.venv/bin/python -m tailorbird.applications applied <job_id> "applied on their site"
```

A database backup is made automatically before every daily run and reprocess. The newest 14 are kept in `data/backups/`.

## Responsible use

- **Apply yourself, honestly.** Tailorbird prepares; you read the posting, check the resume, and decide. Don't use it to mass-apply to roles you haven't read.
- **Keep `facts.md` true.** The honesty checker can only protect you if your facts file is accurate. Every resume claim should be one you can defend in an interview.
- **Eligibility checks are a filter, not legal advice.** They read posting text and can miss or misread wording. Check each posting's requirements, and ask your school's international student office or an immigration adviser about your own situation.
- **Be gentle with sites.** Keep the default limits and delays. Don't add sources whose terms forbid automated access, and don't remove the `robots.txt` check. Never automate LinkedIn or any site that requires you to log in.
- **Protect your data.** Keep `.env` private (`chmod 600`), use a long review-app password, and don't run the review app on public Wi-Fi: it uses plain HTTP on your local network.
- **Not affiliated** with any job board, university or employer named in this repository. Company names in `config/` are public job-board identifiers only.

## Development

```bash
.venv/bin/pip install -r requirements.txt -e .
.venv/bin/pytest -q
```

Tests use made-up companies and people only (`tests/fixtures/`), and never touch the network.

## License

[MIT](LICENSE)
