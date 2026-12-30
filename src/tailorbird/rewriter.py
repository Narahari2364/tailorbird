"""Automatic bullet rewrites through Claude Code in headless mode (`claude -p`), using your
existing Claude Code login. No API key.

One call per job sends a short prompt: the job, its keywords, and each chosen bullet with only the
facts of its own section. The reply must be JSON: {"summary": "...", "bullets": {"key": "..."}}.
Every rewrite then goes through tailorbird.honesty. Bullets that fail are sent back (only those,
with the reasons) for another try, up to MAX_TRIES calls in all. If anything still fails, the job is
flagged and no resume is built.

To keep usage low the call runs with a tiny system prompt, no tools, no MCP servers, no saved
session, and from an empty folder so no project files (CLAUDE.md etc.) are loaded.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from tailorbird import honesty

log = logging.getLogger(__name__)

MAX_TRIES = 3
CLAUDE_TIMEOUT = 240
POSTING_CHARS = 1500

SYSTEM = ("You rewrite resume bullets. Output only JSON, no prose. Use only the facts given for each "
          "bullet's section: never add numbers, tools, people, scope or results that are not in them.")

BASE_RULES = (f"Rewrite each bullet: one sentence, at most {honesty.MAX_BULLET_CHARS} characters, ends with a period. "
         "Keep every number exactly as written. No em or en dashes, no double spaces. Only tools named in that "
         f"section. Also write the summary (at most {honesty.MAX_SUMMARY_CHARS} characters) using only the summary facts.")


DEFAULT_STYLE = ("STAR style: situation or goal, what I did, result. Start with an action verb or a short goal "
                 "clause (\"To automate X, I ...\").")
DEFAULT_SUMMARY = "At most 3 sentences. No list of project names."


def rules_text(style: str = "", summary_rules: str = "") -> str:
    out = BASE_RULES + "\nBullet style:\n" + (style or DEFAULT_STYLE)
    out += "\nSummary rules:\n" + (summary_rules or DEFAULT_SUMMARY)
    return out


RULES = rules_text()




class RewriteError(RuntimeError):
    pass


class UsageLimitError(RewriteError):
    """Your Claude plan hit its usage limit (it refills every 5 hours). Not the job's fault: stop
    tailoring for now and leave the remaining jobs waiting for a later run."""


_USAGE_LIMIT = re.compile(r"usage limit|limit reached|hit your (?:usage )?limit|rate[\s-]?limit|out of (?:extra )?usage|"
                          r"\blimit\b.*\bresets?\b|\bresets? (?:at|in)\b|quota", re.I)


def is_usage_limit(text: str) -> bool:
    return bool(_USAGE_LIMIT.search(text or "")) and "not logged in" not in (text or "").lower()


@dataclass
class RewriteResult:
    rewrite: dict                       # {"summary": str, "bullets": {key: text}}
    tries: int
    failed: dict = field(default_factory=dict)   # {key: [problems]} left after the last try

    @property
    def ok(self) -> bool:
        return not self.failed


def _claude_env() -> dict:
    """Environment for a plain `claude -p` call: drop variables set by an enclosing Claude Code session."""
    return {k: v for k, v in os.environ.items()
            if not (k.startswith("CLAUDE_CODE") or k in ("CLAUDECODE", "CLAUDE_AGENT_SDK_VERSION"))}


def call_claude(prompt: str, timeout: int = CLAUDE_TIMEOUT, system: str = SYSTEM) -> str:
    exe = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    if not os.path.exists(exe):
        raise RewriteError("Claude Code (claude) is not installed or not on PATH")
    cmd = [exe, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
           "--no-session-persistence", "--system-prompt", system]
    with tempfile.TemporaryDirectory() as empty:
        try:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                               cwd=empty, env=_claude_env())
        except subprocess.TimeoutExpired:
            raise RewriteError(f"claude -p took longer than {timeout}s")
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        text = (r.stderr or r.stdout).strip()[:300]
        if is_usage_limit(text):
            raise UsageLimitError(f"Claude usage limit reached: {text}")
        raise RewriteError(f"claude -p failed: {text}")
    if r.returncode != 0 or out.get("is_error"):
        reason = str(out.get("result") or r.stderr or "unknown error").strip()[:300]
        if is_usage_limit(reason):
            raise UsageLimitError(f"Claude usage limit reached: {reason}")
        if "not logged in" in reason.lower():
            reason += " (run `claude` in a terminal and log in once with /login)"
        raise RewriteError(f"claude -p error: {reason}")
    return out.get("result") or ""


def parse_reply(text: str) -> dict:
    """Pull the JSON object out of the model's reply (it may wrap it in a code fence)."""
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise RewriteError(f"no JSON in reply: {text[:200]}")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise RewriteError(f"bad JSON in reply: {e}")
    if not isinstance(data.get("bullets", {}), dict):
        raise RewriteError("reply 'bullets' is not an object")
    return data


def _sections(items: list[tuple[str, str, str]]) -> str:
    """items: (key, section_facts, bullet). Facts are printed once per section."""
    out, seen = [], set()
    for key, facts, bullet in items:
        sec = key.split("#")[0]
        if sec not in seen:
            seen.add(sec)
            out.append(f"\n[{sec}] facts:\n{facts}")
        out.append(f'"{key}": {bullet}')
    return "\n".join(out)


def first_prompt(job_title: str, company: str, keywords: list[str], posting: str,
                 items: list[tuple[str, str, str]], summary_facts: str, rules: str = RULES) -> str:
    return (f"Job: {job_title} at {company}\nKeywords I can use: {', '.join(keywords) or 'none'}\n"
            f"Posting (excerpt): {' '.join(posting.split())[:POSTING_CHARS]}\n\n{rules}\n\n"
            f"Summary facts: {summary_facts}\n\nBullets by section:{_sections(items)}\n\n"
            'Reply as {"summary": "...", "bullets": {"<key>": "<rewritten bullet>", ...}} with every key.')


def retry_prompt(failed: dict, items: dict[str, tuple[str, str]], previous: dict, rules: str = RULES) -> str:
    lines = ["These rewrites failed a check. Fix only these. Use only the section facts shown.", rules, ""]
    for key, problems in failed.items():
        if key == "summary":
            lines.append(f'"summary" was: {previous.get("summary", "")}\nProblems: {"; ".join(problems)}')
            continue
        facts, original = items[key]
        lines.append(f"[{key}] facts:\n{facts}\nOriginal: {original}\nYour version: "
                     f"{previous['bullets'].get(key, '')}\nProblems: {'; '.join(problems)}\n")
    lines.append('Reply as {"summary": "..." (only if it was listed), "bullets": {"<key>": "..."}}.')
    return "\n".join(lines)


def rewrite_job(job_title: str, company: str, keywords: list[str], posting: str,
                items: list[tuple[str, str, str]], summary_facts: str, bullet_check, summary_check,
                rules: str = RULES, call=call_claude, max_tries: int = MAX_TRIES) -> RewriteResult:
    """items: (key, section_facts, original_bullet) for every bullet chosen for this job.
    bullet_check(text, section_facts) and summary_check(text) return lists of problems."""
    by_key = {k: (facts, b) for k, facts, b in items}
    rewrite: dict = {"summary": "", "bullets": {}}
    pending = None
    for attempt in range(1, max_tries + 1):
        prompt = (first_prompt(job_title, company, keywords, posting, items, summary_facts, rules) if attempt == 1
                  else retry_prompt(pending, by_key, rewrite, rules))
        try:
            reply = parse_reply(call(prompt))
        except UsageLimitError:
            raise                      # retrying cannot help until the plan's limit refills
        except RewriteError as e:
            log.warning("Rewrite attempt %d failed: %s", attempt, e)
            if attempt == max_tries:
                raise
            continue
        if attempt == 1 or (pending and "summary" in pending):
            rewrite["summary"] = str(reply.get("summary") or "").strip()
        for key, text in (reply.get("bullets") or {}).items():
            if key in by_key and (attempt == 1 or key in (pending or {})):
                rewrite["bullets"][key] = str(text).strip()

        pending = {}
        for key, (facts, original) in by_key.items():
            text = rewrite["bullets"].get(key)
            if not text:
                pending[key] = ["missing from reply"]
                continue
            probs = bullet_check(text, facts)
            if probs:
                pending[key] = probs
        if rewrite["summary"]:
            probs = summary_check(rewrite["summary"])
            if probs:
                pending["summary"] = probs
        if not pending:
            return RewriteResult(rewrite, attempt)
        log.info("Attempt %d: %d item(s) failed the honesty check", attempt, len(pending))
    return RewriteResult(rewrite, max_tries, failed=pending)
