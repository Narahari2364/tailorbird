"""The daily run, its macOS launchd schedule, and the review app's login item.

    python -m tailorbird.daily                  # run now (morning run, or a rerun if the morning run already happened)
    python -m tailorbird.daily dry-run [--time 18:00]   # what a run would do now (or at that time); changes nothing
    python -m tailorbird.daily status           # schedule, today's runs, X of 30 ready, pause states
    python -m tailorbird.daily pause            # skip scheduled runs until resume (the agent stays installed)
    python -m tailorbird.daily resume
    python -m tailorbird.daily schedule --at 09:00   # install or move the daily run (launchd), and the review app
    python -m tailorbird.daily unschedule       # remove the launchd agents
    python -m tailorbird.daily test-notify      # send one test push (and the email if configured)

Daily target (config/targets.json): 25 to 30 roles ready (tailored) per day. Tailorbird never applies,
submits or fills in application forms; you apply yourself with the tailored resumes.

Schedule (launchd): the morning run at 9:00, then reruns at 12:00, 15:00, 18:00 and 21:00, plus a run when the
Mac starts (a missed run is made up). A rerun only does something while fewer than the daily minimum are
ready today; it fetches only what is new since the last run.

Steps of a run, each isolated so a failure is reported and the rest still run:
  1. back up the database; wait for the network; make sure the review app is up (restart it if not);
  2. discover new roles from the public sources in config/sources.json, with the eligibility filters;
  3. reprocess: re-score with skills.json, re-judge automatic skips, hide duplicates;
  4. tailor strong matches (fit 80+, 6+ matched keywords, software/data/AI), best first, up to the daily
     target. From the 6 PM run, if fewer than the minimum are ready, "Good matches" (fit 70-79, 6+ keywords,
     clean eligibility) fill up to the target. If Claude's usage limit is hit, tailoring pauses (no failure)
     and a later run resumes once the limit refills (every 5 hours);
  5. notify: "X new roles ready." (reruns: only when something new is ready), failures, the summary email, and,
     at the end of the day, how many roles are still waiting for tailoring.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import plistlib
import subprocess
import sys
import time
import traceback
from datetime import date, datetime
from pathlib import Path

from tailorbird import targets
from tailorbird import notify
from tailorbird.config import DATA_DIR, LOGS_DIR, PROJECT_ROOT, REPORTS_DIR, setup_logging

log = logging.getLogger(__name__)

PAUSE_FILE = DATA_DIR / "SCHEDULE_PAUSED"
LOCK_FILE = DATA_DIR / "daily.lock"
STATE_FILE = DATA_DIR / "daily_last_run.json"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
DAILY_LABEL = "com.tailorbird.daily"
APP_LABEL = "com.tailorbird.reviewapp"
DEFAULT_TIME = "09:00"
RUNS_FILE = DATA_DIR / "daily_runs.json"              # today's runs (mode, tailored, ready)
RERUN_EVERY_HOURS = 3
LAST_RUN_HOUR = 21                                     # no reruns start after 9 PM
GOOD_TIER_HOUR = 18                                    # from the 6 PM run, the good tier may fill the day
EARLIEST_MORNING = (8, 50)                             # a start-up run before this waits for the 9:00 run
USAGE_REFILL_HOURS = 5
REVIEW_APP_URL = "http://127.0.0.1:8765/login"


# --------------------------------------------------------------------------- choosing what to tailor

def tailor_queue(conn, limit: int | None = None) -> list[int]:
    from tailorbird import matches
    return matches.tailor_queue(conn, limit or matches.DAILY_TAILOR)


# --------------------------------------------------------------------------- the run

def wait_for_network(timeout_s: int = 300, probe: str = "https://raw.githubusercontent.com") -> bool:
    """After the Mac wakes, Wi-Fi can take a minute to come back. Wait (up to 5 minutes) until a site answers."""
    import urllib.error
    import urllib.request
    end = time.monotonic() + timeout_s
    while True:
        try:
            urllib.request.urlopen(urllib.request.Request(probe, method="HEAD"), timeout=10)
            return True
        except urllib.error.HTTPError:
            return True                              # the site answered, so the network is up
        except Exception:
            if time.monotonic() >= end:
                return False
            time.sleep(10)


def _python() -> str:
    return str(PROJECT_ROOT / ".venv" / "bin" / "python")


class Run:
    def __init__(self):
        self.steps: list[dict] = []
        self.started = targets.now()

    def step(self, name: str, fn, *args, **kw):
        t0 = time.time()
        print(f"== {name}", flush=True)
        try:
            result = fn(*args, **kw)
            self.steps.append({"step": name, "ok": True, "seconds": round(time.time() - t0)})
            return result
        except BaseException as e:            # SystemExit from a sub-command counts as a failure too
            if isinstance(e, KeyboardInterrupt):
                raise
            log.exception("daily step %s failed", name)
            self.steps.append({"step": name, "ok": False, "seconds": round(time.time() - t0),
                               "error": f"{type(e).__name__}: {str(e)[:300]}"})
            print(traceback.format_exc(), flush=True)
            return None

    def skip(self, name: str, why: str) -> None:
        self.steps.append({"step": name, "ok": True, "skipped": why})
        print(f"== {name}: skipped ({why})", flush=True)


def _ok_or_raise(fn, *args, **kw):
    rc = fn(*args, **kw)
    if rc not in (0, None):
        raise RuntimeError(f"a source failed (see reports/{targets.today().isoformat()}.md)")
    return rc


def _subprocess(args: list[str]) -> None:
    r = subprocess.run([_python(), "-m", *args], cwd=PROJECT_ROOT)
    if r.returncode not in (0,):
        raise RuntimeError(f"{' '.join(args)} exited with {r.returncode}")


# --------------------------------------------------------------------------- today's state

def _today() -> str:
    return targets.today().isoformat()


def runs_today() -> list[dict]:
    if RUNS_FILE.exists():
        data = json.loads(RUNS_FILE.read_text())
        if data.get("date") == _today():
            return data.get("runs", [])
    return []


def record_run(entry: dict) -> None:
    data = json.loads(RUNS_FILE.read_text()) if RUNS_FILE.exists() else {}
    if data.get("date") != _today():
        data = {"date": _today(), "runs": runs_today()}
    data.setdefault("runs", []).append(entry)
    DATA_DIR.mkdir(exist_ok=True)
    RUNS_FILE.write_text(json.dumps(data, indent=1))


def _day_flag(key: str) -> bool:
    if not RUNS_FILE.exists():
        return False
    data = json.loads(RUNS_FILE.read_text())
    return data.get("date") == _today() and bool(data.get(key))


def _set_day_flag(key: str) -> None:
    data = json.loads(RUNS_FILE.read_text()) if RUNS_FILE.exists() else {}
    if data.get("date") != _today():
        data = {"date": _today(), "runs": []}
    data[key] = targets.now().isoformat(timespec="seconds")
    RUNS_FILE.write_text(json.dumps(data, indent=1))


def tailored_today(conn, day: str | None = None) -> int:
    """Resumes made today (any status since): counts against the 30 a day."""
    day = day or _today()
    return conn.execute("SELECT COUNT(*) FROM applications WHERE substr(json_extract(notes, '$.tailored_at'), 1, 10) = ?",
                        (day,)).fetchone()[0]


def ready_today(conn, day: str | None = None) -> int:
    """Roles tailored today that are ready to apply to (or already applied to): the "X of 30" number."""
    day = day or _today()
    return conn.execute("SELECT COUNT(*) FROM applications a JOIN jobs j ON j.id = a.job_id WHERE "
                        "substr(json_extract(a.notes, '$.tailored_at'), 1, 10) = ? AND j.status IN ('tailored', 'applied')",
                        (day,)).fetchone()[0]


def usage_pause() -> dict | None:
    """The Claude usage-limit pause, if tailoring is still waiting for the limit to refill."""
    from tailorbird.tailor import USAGE_PAUSE_FILE
    if not USAGE_PAUSE_FILE.exists():
        return None
    data = json.loads(USAGE_PAUSE_FILE.read_text())
    at = datetime.fromisoformat(data["at"])
    data["refilled"] = (targets.now() - at).total_seconds() >= USAGE_REFILL_HOURS * 3600
    return data


def decide(now: datetime, runs: list[dict], ready: int) -> tuple[str, str]:
    """What this run should be: ('morning' | 'rerun' | 'skip', why)."""
    from tailorbird import matches
    if PAUSE_FILE.exists():
        return "skip", "schedule paused"
    morning_done = any(r.get("mode") == "morning" and r.get("finished") for r in runs)
    if not morning_done:
        if (now.hour, now.minute) < EARLIEST_MORNING:
            return "skip", "too early: the morning run starts at 9:00"
        return "morning", "first run today"
    if ready >= matches.DAILY_MIN:
        return "skip", f"{ready} roles ready today (target {matches.DAILY_MIN} to {matches.DAILY_TAILOR} reached)"
    if now.hour > LAST_RUN_HOUR or (now.hour == LAST_RUN_HOUR and now.minute > 30):
        return "skip", "after 9 PM: no more reruns today"
    return "rerun", f"only {ready} ready today (under {matches.DAILY_MIN})"


# --------------------------------------------------------------------------- the review app

def review_app_up(timeout: float = 5.0) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(REVIEW_APP_URL, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_review_app() -> str:
    if review_app_up():
        return "running"
    _launchctl("kickstart", "-k", f"gui/{os.getuid()}/{APP_LABEL}")
    for _ in range(10):
        time.sleep(2)
        if review_app_up():
            return "restarted"
    raise RuntimeError("the review app did not come back after a restart (see logs/review_app.log)")


def _acquire_lock(wait_seconds: int = 0):
    DATA_DIR.mkdir(exist_ok=True)
    lock = open(LOCK_FILE, "w")
    deadline = time.time() + wait_seconds
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock
        except BlockingIOError:
            if time.time() >= deadline:
                lock.close()
                return None
            time.sleep(5)


# --------------------------------------------------------------------------- the run

def end_of_day(now: datetime) -> None:
    """At the last run of the day: if roles are still waiting for tailoring (usage limit), say so once."""
    if now.hour < LAST_RUN_HOUR or _day_flag("waiting_pushed"):
        return
    up = usage_pause()
    if up and up.get("waiting"):
        n = len(up["waiting"])
        notify.push(f"{n} role{'s' if n != 1 else ''} still waiting for a resume",
                    "Claude's usage limit paused tailoring today. Tomorrow's 9:00 run picks them up first.",
                    tags="hourglass")
        _set_day_flag("waiting_pushed")


def run_daily(now: datetime | None = None) -> int:
    from tailorbird import discover, matches, reprocess, targets
    from tailorbird.db import backup_db, init_db
    from tailorbird.keywords import KeywordMatcher
    now = now or targets.now()
    lock = _acquire_lock(wait_seconds=180)
    if lock is None:
        print("Another daily run is still going; not starting a second one.")
        return 1
    conn = init_db()
    mode, why = decide(now, runs_today(), ready_today(conn))
    print(f"== mode: {mode} ({why})", flush=True)
    if mode == "skip":
        end_of_day(now)
        return 0
    run = Run()
    since = run.started.isoformat(timespec="seconds")
    run.step("backup", backup_db, "daily-run")
    if not wait_for_network():
        print("== network: still not reachable after 5 minutes; going on anyway", flush=True)
    run.step("review app", ensure_review_app)
    cfg = targets.sources()
    limits = {name: cfg["per_run_limit"] for name in cfg["enabled"]}
    limits["boards"] = cfg["boards_per_run"]
    run.step("discover", _ok_or_raise, discover.run, cfg["enabled"], limits, backup=False)
    conn = init_db()
    run.step("reprocess", reprocess.reprocess, conn, KeywordMatcher())
    room = max(0, matches.DAILY_TAILOR - tailored_today(conn))
    up = usage_pause()
    queue: list[int] = []
    if up and not up["refilled"]:
        run.skip("tailor", f"Claude usage limit: {len(up.get('waiting') or [])} roles waiting until it refills "
                           f"(paused at {up['at'][11:16]}, refills after {USAGE_REFILL_HOURS} hours)")
    elif room == 0:
        run.skip("tailor", f"{matches.DAILY_TAILOR} resumes already made today")
    else:
        queue = run.step("choose strong matches", tailor_queue, conn, room) or []
        ready = ready_today(conn)
        if now.hour >= GOOD_TIER_HOUR and ready + len(queue) < matches.DAILY_MIN and len(queue) < room:
            good = run.step("choose good matches (fit 70-79)", matches.good_queue, conn, room - len(queue)) or []
            if good:
                matches.mark_good(conn, good)
                queue += good
        if queue:
            run.step(f"tailor {len(queue)} jobs", _tailor, queue)
        else:
            run.skip("tailor", "no new matches to tailor")
    conn = init_db()
    rc = finish(conn, run, since, queue, mode=mode)
    record_run({"mode": mode, "started": since, "finished": targets.now().isoformat(timespec="seconds"),
                "tailored": len(new_matches(conn, since)), "ready_after": ready_today(conn),
                "failed": [x["step"] for x in run.steps if not x["ok"]]})
    end_of_day(now)
    return rc


def _tailor(queue: list[int]) -> None:
    from tailorbird.tailor import EXIT_USAGE_LIMIT
    r = subprocess.run([_python(), "-m", "tailorbird.tailor", "--jobs", ",".join(map(str, queue))], cwd=PROJECT_ROOT)
    if r.returncode == EXIT_USAGE_LIMIT:
        print("Claude usage limit reached: tailoring paused; a later run resumes it.", flush=True)
        return                                  # not a failure
    if r.returncode != 0:
        raise RuntimeError(f"tailoring exited with {r.returncode} (some jobs failed; see the tailor report)")


def dry_run(now: datetime | None = None) -> None:
    """Print what a run would do now (or at `now`), without discovering, tailoring or notifying."""
    from tailorbird import matches
    from tailorbird.db import init_db
    from tailorbird.sources import boards
    now = now or targets.now()
    conn = init_db()
    ready, made = ready_today(conn), tailored_today(conn)
    mode, why = decide(now, runs_today(), ready)
    print(f"At {now:%H:%M}: {mode} ({why})")
    print(f"Today: {ready} of {matches.DAILY_TAILOR} ready ({made} resumes made today)")
    if mode == "skip":
        return
    from tailorbird import targets
    enabled = targets.sources()["enabled"]
    names = [f"{len(boards.boards())} company boards" if n == "boards" else n for n in enabled]
    print(f"Would discover from: {', '.join(names)}")
    room = max(0, matches.DAILY_TAILOR - made)
    up = usage_pause()
    if up and not up["refilled"]:
        print(f"Tailoring paused: Claude usage limit since {up['at']}; {len(up.get('waiting') or [])} roles waiting")
        return
    q = matches.tailor_queue(conn, room)
    print(f"Would tailor {len(q)} strong matches (room for {room} today, before new discoveries):")
    for r in [conn.execute("SELECT company, title, source FROM jobs WHERE id = ?", (j,)).fetchone() for j in q]:
        print(f"  - {r['company']}: {r['title']} ({r['source']})")
    if now.hour >= GOOD_TIER_HOUR and ready + len(q) < matches.DAILY_MIN and len(q) < room:
        g = matches.good_queue(conn, room - len(q))
        print(f"Would add {len(g)} good matches (fit 70-79):")
        for r in [conn.execute("SELECT company, title, source FROM jobs WHERE id = ?", (j,)).fetchone() for j in g]:
            print(f"  - {r['company']}: {r['title']} ({r['source']})")


def new_matches(conn, since: str) -> list:
    """Strong matches whose resume was tailored during this run."""
    return conn.execute("SELECT j.company, j.title, j.source FROM jobs j JOIN applications a ON a.job_id = j.id "
                        "WHERE j.status = 'tailored' AND a.resume_path IS NOT NULL AND "
                        "json_extract(a.notes, '$.tailored_at') >= ? ORDER BY j.id", (since,)).fetchall()


def finish(conn, run: Run, since: str, queue: list[int] | None = None, mode: str = "morning") -> int:
    from tailorbird import matches
    fresh = new_matches(conn, since)
    open_matches = conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'tailored'").fetchone()[0]
    n = len(fresh)
    ready = ready_today(conn)
    if mode == "morning":
        notify.push(f"{n} new role{'s' if n != 1 else ''} ready.",
                    f"Today: {ready} of {matches.DAILY_TAILOR} ready. {open_matches} in New matches in the Tailorbird app.",
                    tags="briefcase")
    elif n:
        notify.push(f"{n} more role{'s' if n != 1 else ''} ready.",
                    f"Today: {ready} of {matches.DAILY_TAILOR} ready. {open_matches} in New matches.", tags="briefcase")
    failed = [s for s in run.steps if not s["ok"]]
    if failed:
        notify.push("Tailorbird daily run had problems",
                    "; ".join(f"{s['step']}: {s['error'][:120]}" for s in failed), priority="high", tags="warning")
    today = targets.today().isoformat()
    not_done = len(queue or []) - n
    lines = [f"Tailorbird {'daily summary' if mode == 'morning' else 'rerun'}, {today} {targets.now():%H:%M}",
             f"Today: {ready} of {matches.DAILY_TAILOR} ready.", "",
             f"New matched roles with tailored resumes ({n}):"] + \
            [f"  - {r['company']}: {r['title']} ({r['source']})" for r in fresh] + (["  (none)"] if not fresh else []) + \
            ([f"  ({not_done} chosen but not tailored: see logs/daily.log)"] if not_done > 0 else []) + \
            ["", f"All open matches in the app: {open_matches}", "", "Steps:"] + \
            [f"  - {s['step']}: " + ("skipped, " + s["skipped"] if s.get("skipped") else
                                    "ok" if s["ok"] else "FAILED: " + s["error"][:200]) for s in run.steps]
    body = "\n".join(lines) + "\n"
    REPORTS_DIR.mkdir(exist_ok=True)
    report = REPORTS_DIR / f"daily_run_{today}.md"
    with open(report, "w" if mode == "morning" or not report.exists() else "a") as f:
        f.write(body if mode == "morning" else "\n---\n\n" + body)
    if mode == "morning":
        notify.email(f"Tailorbird: {n} new matched role{'s' if n != 1 else ''} ({today})", body)
    STATE_FILE.write_text(json.dumps({"started": run.started.isoformat(timespec="seconds"),
                                      "finished": targets.now().isoformat(timespec="seconds"),
                                      "steps": run.steps}, indent=1))
    print(body)
    return 1 if failed else 0


# --------------------------------------------------------------------------- launchd

def _env_path() -> str:
    claude = Path.home() / ".local" / "bin"
    return ":".join([str(PROJECT_ROOT / ".venv" / "bin"), str(claude), "/opt/homebrew/bin", "/usr/local/bin",
                     "/usr/bin", "/bin", "/usr/sbin", "/sbin"])


def run_times(at: str) -> list[tuple[int, int]]:
    """The morning run, then a rerun every 3 hours up to 9 PM."""
    hour, minute = (int(x) for x in at.split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"bad time {at!r}; use HH:MM, 24-hour")
    times = [(hour, minute)]
    while times[-1][0] + RERUN_EVERY_HOURS <= LAST_RUN_HOUR:
        times.append((times[-1][0] + RERUN_EVERY_HOURS, minute))
    return times


CAFFEINATE = "/usr/bin/caffeinate"   # -i: the Mac doesn't idle-sleep until the run ends (a closed lid still sleeps)


def daily_plist(at: str) -> dict:
    return {"Label": DAILY_LABEL, "ProgramArguments": [CAFFEINATE, "-i", _python(), "-m", "tailorbird.daily"],
            "WorkingDirectory": str(PROJECT_ROOT),
            "StartCalendarInterval": [{"Hour": h, "Minute": m} for h, m in run_times(at)],
            "RunAtLoad": True,                    # the Mac was off at run time: run as soon as it is on
            "EnvironmentVariables": {"PATH": _env_path(), "HOME": str(Path.home())},
            "StandardOutPath": str(LOGS_DIR / "daily.log"), "StandardErrorPath": str(LOGS_DIR / "daily.log"),
            "ProcessType": "Background"}


def app_plist() -> dict:
    return {"Label": APP_LABEL, "ProgramArguments": [_python(), "-m", "tailorbird.review_app"],
            "WorkingDirectory": str(PROJECT_ROOT), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
            "EnvironmentVariables": {"PATH": _env_path(), "HOME": str(Path.home())},
            "StandardOutPath": str(LOGS_DIR / "review_app.log"), "StandardErrorPath": str(LOGS_DIR / "review_app.log")}


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _install(label: str, plist: dict) -> Path:
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(exist_ok=True)
    path = AGENTS_DIR / f"{label}.plist"
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{label}")           # reload cleanly if it was installed before
    with open(path, "wb") as f:
        plistlib.dump(plist, f)
    for _ in range(6):                    # bootout finishes in the background: retry "Input/output error"
        r = _launchctl("bootstrap", domain, str(path))
        if r.returncode == 0:
            break
        time.sleep(2)
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap {label} failed: {r.stderr.strip() or r.stdout.strip()}")
    return path


def schedule(at: str) -> None:
    times = ", ".join(f"{h:02d}:{m:02d}" for h, m in run_times(at))
    print(f"Daily run at {at}, reruns while under target ({times}), and at Mac start-up: "
          f"{_install(DAILY_LABEL, daily_plist(at))}")
    print(f"Review app at login (kept running): {_install(APP_LABEL, app_plist())}")


def unschedule() -> None:
    for label in (DAILY_LABEL, APP_LABEL):
        _launchctl("bootout", f"gui/{os.getuid()}/{label}")
        (AGENTS_DIR / f"{label}.plist").unlink(missing_ok=True)
        print(f"Removed {label}")


def status() -> None:
    from tailorbird import matches
    from tailorbird.db import init_db
    path = AGENTS_DIR / f"{DAILY_LABEL}.plist"
    if path.exists():
        t = plistlib.loads(path.read_bytes())["StartCalendarInterval"]
        t = t if isinstance(t, list) else [t]
        print("Daily run: " + ", ".join(f"{x['Hour']:02d}:{x['Minute']:02d}" for x in t) +
              " (first is the morning run; the rest only while under target), and at Mac start-up")
    else:
        print("Daily run: not scheduled")
    print(f"Review app: {'running' if review_app_up() else 'NOT responding'} "
          f"({'installed at login' if (AGENTS_DIR / f'{APP_LABEL}.plist').exists() else 'not installed'})")
    print(f"Paused: {'yes: ' + PAUSE_FILE.read_text().strip() if PAUSE_FILE.exists() else 'no'}")
    conn = init_db()
    print(f"Today: {ready_today(conn)} of {matches.DAILY_TAILOR} ready ({tailored_today(conn)} resumes made today)")
    runs = runs_today()
    if runs:
        for r in runs:
            extra = f", {r['tailored']} tailored, {r['ready_after']} ready after" if "tailored" in r else ""
            bad = f", FAILED: {', '.join(r['failed'])}" if r.get("failed") else ""
            print(f"  {r['mode']}: {r['started'][11:16]} to {str(r.get('finished') or '')[11:16]}{extra}{bad}")
    else:
        print("  no run yet today")
    up = usage_pause()
    if up:
        print(f"Claude usage limit: hit at {up['at']}; {len(up.get('waiting') or [])} roles waiting"
              f" ({'refilled, next run resumes' if up['refilled'] else 'waiting to refill'})")
    if STATE_FILE.exists():
        st = json.loads(STATE_FILE.read_text())
        bad = [x["step"] for x in st["steps"] if not x["ok"]]
        print(f"Last run: {st['started']} to {st['finished']}; " + (f"failed steps: {', '.join(bad)}" if bad else "all steps ok"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tailorbird.daily", description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", nargs="?", default="run",
                    choices=["run", "dry-run", "status", "pause", "resume", "schedule", "unschedule",
                             "test-notify"])
    ap.add_argument("--at", default=DEFAULT_TIME, help="with schedule: morning run time, HH:MM 24-hour (default 09:00)")
    ap.add_argument("--time", help="with dry-run: pretend it is this time today, HH:MM (e.g. 18:00)")
    args = ap.parse_args(argv)
    setup_logging()
    if args.cmd == "run":
        return run_daily()
    if args.cmd == "dry-run":
        now = targets.now()
        if args.time:
            h, m = (int(x) for x in args.time.split(":"))
            now = now.replace(hour=h, minute=m)
        dry_run(now)
        return 0
    if args.cmd == "status":
        status()
    elif args.cmd == "pause":
        DATA_DIR.mkdir(exist_ok=True)
        PAUSE_FILE.write_text(f"paused {targets.now().isoformat(timespec='seconds')}\n")
        print("Daily runs paused. Resume with: python -m tailorbird.daily resume")
    elif args.cmd == "resume":
        PAUSE_FILE.unlink(missing_ok=True)
        print("Daily runs resumed.")
    elif args.cmd == "schedule":
        schedule(args.at)
    elif args.cmd == "unschedule":
        unschedule()
    elif args.cmd == "test-notify":
        p = notify.push("Tailorbird test", f"Notifications work ({targets.now():%H:%M}).", tags="tada")
        m = notify.email("Tailorbird test email", "If you can read this, the daily summary email works.\n")
        print(f"push sent: {p}; email sent: {m}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
