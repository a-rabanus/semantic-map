"""Call Claude through the headless Claude Code CLI (`claude -p`) for eval-set tooling.

Development tooling only - never used by the service at runtime. Each call runs with no
tools, a minimal system prompt, no session persistence, and a JSON schema for structured
output. When the account's usage limit is hit, the call sleeps until the next retry time
(default 01:15 local, or a reset time named in the error) and tries again.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
import time

LIMIT_PATTERNS = re.compile(r"session limit|usage limit|rate limit|limit reached|hit your|429|overloaded|quota", re.I)
DEFAULT_RETRY = dt.time(1, 15)
STATS = {"calls": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "waits": 0}


def _next_retry(message: str) -> dt.datetime:
    now = dt.datetime.now()
    # The user asked to retry at 01:15 local time: use it whenever it is still ahead tonight.
    user_retry = now.replace(hour=DEFAULT_RETRY.hour, minute=DEFAULT_RETRY.minute, second=0, microsecond=0)
    if now < user_retry <= now + dt.timedelta(hours=6):
        return user_retry
    m = re.search(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)", message, re.I)
    if m:
        hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        target = now.replace(hour=hour, minute=int(m.group(2) or 0), second=0, microsecond=0)
    else:
        target = now.replace(hour=DEFAULT_RETRY.hour, minute=DEFAULT_RETRY.minute, second=0,
                             microsecond=0)
    if target <= now:  # retry time already passed (limit hit again): try again in an hour
        target = now + dt.timedelta(minutes=60)
    return target + dt.timedelta(minutes=1)


def call(prompt: str, schema: dict, system: str, model: str = "sonnet", timeout: int = 600,
         max_attempts: int = 8) -> dict:
    """Run one structured call; returns the parsed structured output."""
    for attempt in range(max_attempts):
        with tempfile.TemporaryDirectory() as cwd:  # empty cwd: no project CLAUDE.md context
            try:
                proc = subprocess.run(
                    ["claude", "-p", prompt, "--model", model, "--system-prompt", system,
                     "--tools", "", "--no-session-persistence", "--json-schema", json.dumps(schema),
                     "--output-format", "json"],
                    capture_output=True, text=True, timeout=timeout, cwd=cwd)
            except subprocess.TimeoutExpired:
                print(f"  claude call timed out (attempt {attempt + 1})", file=sys.stderr, flush=True)
                continue
        out = proc.stdout.strip()
        try:
            d = json.loads(out)
        except json.JSONDecodeError:
            d = {"is_error": True, "result": out or proc.stderr}
        text = str(d.get("result", "")) + " " + proc.stderr
        if d.get("is_error") or proc.returncode != 0 or d.get("structured_output") is None:
            if LIMIT_PATTERNS.search(text):
                target = _next_retry(text)
                STATS["waits"] += 1
                print(f"  usage limit hit ({text.strip()[:120]!r}); waiting until {target:%H:%M}",
                      file=sys.stderr, flush=True)
                time.sleep(max(60, (target - dt.datetime.now()).total_seconds()))
                continue
            print(f"  claude call failed (attempt {attempt + 1}): {text.strip()[:200]}",
                  file=sys.stderr, flush=True)
            time.sleep(10 * (attempt + 1))
            continue
        STATS["calls"] += 1
        STATS["cost_usd"] += d.get("total_cost_usd") or 0
        u = d.get("usage") or {}
        STATS["input_tokens"] += (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                  + u.get("cache_read_input_tokens", 0))
        STATS["output_tokens"] += u.get("output_tokens", 0)
        return d["structured_output"]
    raise RuntimeError("claude call failed repeatedly")
