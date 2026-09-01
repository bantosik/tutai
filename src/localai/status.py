"""System status — one answer to "what is running, what is queued, what
failed, what needs me".

The work happens in three places and nothing joined them before. The
voice-memo pipeline in particular was invisible to every tool here: it
keeps excellent records, in files no LocalAI surface ever read.

    inbox.jsonl        lane counts + unread — what needs me, what is queued
    launchctl print    the pipeline agent's run counter and last exit code
    vmpipeline.log     its most recent non-routine lines — what failed
    failures.jsonl     recordings that exhausted their attempts: a real
                       dead letter that nothing surfaced

`runs` from launchctl is the heartbeat the pipeline's own PIPELINE.md
lists as missing ("a clean pass writes nothing, so 'the agent has not run
since Tuesday' is not directly detectable"). launchd counts every pass,
quiet ones included, so the counter answers it without the pipeline
having to touch a file. It resets when the agent is re-bootstrapped or on
reboot, so read it as "is this thing alive", not as a lifetime total.

Every source degrades to None rather than raising. A machine without the
voice-memo pipeline installed gets a status page about its inbox, not a
500.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The voice-memo pipeline lives in its own repo (projects/vmfetch) and is
# scheduled by its own LaunchAgent. These are its documented, home-relative
# output paths; env vars exist so a test — or a second machine that puts
# them elsewhere — doesn't have to patch module globals.
PIPELINE_LABEL = os.environ.get("LOCALAI_PIPELINE_LABEL", "com.systizen.vmpipeline")
PIPELINE_LOG = Path(
    os.environ.get("LOCALAI_PIPELINE_LOG", "~/Library/Logs/vmpipeline.log")
).expanduser()
PIPELINE_FAILURES = Path(
    os.environ.get(
        "LOCALAI_PIPELINE_FAILURES",
        "~/Library/Application Support/vmtranscribe/failures.jsonl",
    )
).expanduser()

# vmtranscribe's own MAX_ATTEMPTS. A name that reaches it is never retried
# by anything, which is what makes it a dead letter rather than a backlog.
DEAD_LETTER_ATTEMPTS = 3

# How many non-routine log entries to carry in the snapshot. Enough to see
# a pattern, few enough that the strip stays a strip.
RECENT_KEEP = 5

_STATE_RE = re.compile(r"^\s*state\s*=\s*(.+?)\s*$", re.MULTILINE)
_RUNS_RE = re.compile(r"^\s*runs\s*=\s*(\d+)\s*$", re.MULTILINE)
_EXIT_RE = re.compile(r"^\s*last exit code\s*=\s*(-?\d+)\s*$", re.MULTILINE)


# ── pure parsers (mirrors doctor.py: parse text, decide separately) ──────

def parse_agent(output: str | None) -> dict[str, Any] | None:
    """Pull state / runs / last exit code out of `launchctl print`.

    None means the agent isn't loaded at all — launchctl exits non-zero
    and the caller passes None. That is a different condition from
    "loaded but never run", which comes back with runs=0.
    """
    if not output:
        return None
    state = _STATE_RE.search(output)
    runs = _RUNS_RE.search(output)
    exit_code = _EXIT_RE.search(output)
    return {
        "state": state.group(1) if state else None,
        "runs": int(runs.group(1)) if runs else None,
        "last_exit": int(exit_code.group(1)) if exit_code else None,
    }


def parse_log(text: str, keep: int = RECENT_KEEP, now: datetime | None = None) -> dict[str, Any]:
    """Last write time plus the most recent non-routine entries.

    `level: info` is routine by definition — the same rule logscan applies
    to DEBUG/INFO from the logging module. It is the level that decides,
    not the event name, so a future stage's new info event cannot quietly
    become noise here and a new failure cannot quietly be hidden.

    A line that doesn't parse as a JSON object is itself reported: the
    pipeline's own tagger promises one JSON object per line, so a line
    that isn't one means something wrote past it.
    """
    last_ts: str | None = None
    recent: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError
        except ValueError:
            recent.append({"level": "error", "event": "unparsed", "message": line[:200]})
            continue
        if entry.get("ts"):
            last_ts = str(entry["ts"])
        if str(entry.get("level", "")).lower() != "info":
            recent.append(entry)
    return {
        "last_write": last_ts,
        "last_write_age_s": _age_s(last_ts, now),
        "recent": recent[-keep:],
        "problem_count": len(recent),
    }


def parse_failures(text: str, attempts: int = DEAD_LETTER_ATTEMPTS) -> list[dict[str, Any]]:
    """Names that exhausted their attempt budget. Append-only with last
    entry winning, same fold vmtranscribe itself does — a name that later
    succeeds is not re-listed, because a success writes to the ledger and
    stops appending failures.
    """
    latest: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # a torn last line must not hide the rest
        if isinstance(entry, dict) and entry.get("name"):
            latest[str(entry["name"])] = entry
    return [
        {"name": e["name"], "attempts": e.get("attempts"), "error": str(e.get("error", ""))[:200]}
        for e in latest.values()
        if int(e.get("attempts") or 0) >= attempts
    ]


def _age_s(ts: str | None, now: datetime | None = None) -> float | None:
    if not ts:
        return None
    try:
        when = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, ((now or datetime.now(timezone.utc)) - when).total_seconds())


# ── IO ───────────────────────────────────────────────────────────────────

def _launchctl(label: str) -> str | None:
    try:
        cp = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True, text=True, timeout=5.0, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return cp.stdout if cp.returncode == 0 else None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def pipeline_status(
    label: str = PIPELINE_LABEL,
    log: Path = PIPELINE_LOG,
    failures: Path = PIPELINE_FAILURES,
) -> dict[str, Any]:
    """Everything knowable about the voice-memo pipeline from outside it."""
    agent = parse_agent(_launchctl(label))
    out: dict[str, Any] = {"label": label, "installed": agent is not None}
    out.update(agent or {"state": None, "runs": None, "last_exit": None})
    out.update(parse_log(_read(log)))
    out["dead_letter"] = parse_failures(_read(failures))
    return out


def snapshot(inbox: Any) -> dict[str, Any]:
    """The whole picture. `inbox` is an InboxStore (duck-typed so tests
    can pass a stub)."""
    lanes: dict[str, int] = {}
    # {stage: {status: count}} — what has actually been done to the
    # library, which lane counts cannot answer: an item that a workflow
    # consumed stays in `library`, because it is still durable content.
    stages: dict[str, dict[str, int]] = {}
    # {workflow: count} — offered and not yet run. This is the only number
    # that is work waiting on a person; stage counts are history.
    offers: dict[str, int] = {}
    unread = 0
    try:
        for item in inbox.items():
            lane = str(item.get("lane", "library"))
            lanes[lane] = lanes.get(lane, 0) + 1
            if not item.get("read"):
                unread += 1
            for name, rec in (item.get("proposals") or {}).items():
                if rec.get("proposed") and name not in (item.get("stages") or {}):
                    offers[str(name)] = offers.get(str(name), 0) + 1
            for name, rec in (item.get("stages") or {}).items():
                status = str(rec.get("status", "?"))
                stages.setdefault(str(name), {})[status] = (
                    stages.setdefault(str(name), {}).get(status, 0) + 1
                )
    except Exception:
        logger.exception("inbox fold failed while building status")
    pipeline = pipeline_status()
    # One boolean the UI can colour on, computed here so the strip and the
    # menu bar can't disagree about what counts as trouble.
    needs_attention = bool(
        lanes.get("triage")
        or lanes.get("failed")
        # A stage that refused its input is a prompt that needs work, and
        # nothing else in the system would ever mention it.
        or any(st.get("rejected") or st.get("failed") for st in stages.values())
        or pipeline["dead_letter"]
        or (pipeline["last_exit"] not in (None, 0))
    )
    return {
        "inbox": {"lanes": lanes, "unread": unread, "total": sum(lanes.values()),
                  "stages": stages, "offers": offers},
        "pipeline": pipeline,
        "needs_attention": needs_attention,
    }
