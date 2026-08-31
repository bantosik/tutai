"""`localai-ingest` — take finished voice-memo transcripts into the inbox.

The voice-memo pipeline (`projects/vmfetch`) has been writing transcript
JSON into `~/VoiceMemoTranscripts` for months and nothing read it. The
producer is the well-built half: atomic temp-then-rename, a ledger, a
retry taxonomy, a dead letter. This is the consumer, and it is deliberately
the same shape so the two halves fail the same way.

    localai-ingest                 # one pass: whatever is new
    localai-ingest --dry-run       # say what it would do, touch nothing

Reconciliation by scan, not a watcher. The scan treats "already present"
and "just arrived" identically, so the backlog of files sitting there
today is ingested by exactly the code path that will handle tomorrow's —
no separate backfill mode, and nothing missed while the agent was not
running. Both `PIPELINE.md` and the automation framework arrive at the
same rule from different directions: the watcher is a latency
optimisation, the scan is the source of truth.

Run it by hand, or wire it as a third stage in `vmpipeline.sh` — it emits
one JSON object per line on stderr and keeps stdout empty, which is what
that script's tagger expects.

Identity: the server hashes the transcript text and refuses a second copy
of content it already holds. The ledger here is the fast path (don't read
119 files to discover they are all known); the hash is the one that
cannot drift.
"""

from __future__ import annotations

import argparse
import datetime
import errno
import fcntl
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

DEFAULT_SRC = Path("~/VoiceMemoTranscripts").expanduser()
DEFAULT_MAX_FILES = 50
LEDGER_NAME = "ingested.txt"
SKILL = "voice-memo"

_failed = False


class Abandon(Exception):
    """A server- or config-level fault. Stop the pass; touch no ledger.

    The distinction matters: without it, a server that is simply down
    would walk the whole backlog logging one failure per file, which
    buries the single real cause under a hundred symptoms.
    """


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(level: str, event: str, **extra: Any) -> None:
    """One JSON object per line on stderr. stdout stays empty so this can
    be piped by vmpipeline.sh's stage tagger without losing anything."""
    line = {"ts": _now(), "level": level, "event": event, **extra}
    sys.stderr.write(json.dumps(line, ensure_ascii=False) + "\n")
    sys.stderr.flush()


def read_ledger(fh: Any) -> set[str]:
    fh.seek(0)
    return {line.strip() for line in fh if line.strip()}


def scan(src: Path) -> list[str]:
    """Transcript filenames, oldest first.

    Sorted by name, not mtime: these names start with the recording's
    timestamp, while the mtimes reflect when transcription happened —
    which is the order the *pipeline* got to them, not the order they
    were spoken. Same reasoning vmtranscribe documents for its own scan.
    """
    names = []
    try:
        entries = list(os.scandir(src))
    except OSError as exc:
        raise Abandon(f"cannot read {src}: {exc}") from exc
    for entry in entries:
        if entry.name.startswith(".") or not entry.name.endswith(".json"):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        names.append(entry.name)
    return sorted(names)


def load_transcript(path: Path) -> dict[str, Any] | None:
    """The record, or None when the file is not one. Returning None rather
    than raising keeps one malformed file from ending the pass."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log("warn", "unreadable", file=path.name, error=str(exc)[:200])
        return None
    if not isinstance(data, dict) or not str(data.get("text", "")).strip():
        log("warn", "skipped_empty", file=path.name)
        return None
    return data


def request_body(record: dict[str, Any]) -> dict[str, Any]:
    """The ingest payload for one transcript record.

    `meta` carries only the provenance the transcript already had — the
    recording it came from, when it was made, how long, which language,
    which model. No hash: the server computes that from the text, so the
    identity rule lives in one place rather than being asserted by every
    caller that ever posts here.
    """
    return {
        "text": str(record.get("text", "")).strip(),
        "skill": SKILL,
        "source": "memo",
        "meta": {
            k: record[k]
            for k in ("source", "source_mtime", "duration_seconds", "language", "model")
            if k in record
        },
    }


def post(client: httpx.Client, record: dict[str, Any], name: str) -> dict[str, Any]:
    body = request_body(record)
    try:
        r = client.post("/inbox/ingest", json=body)
    except httpx.RequestError as exc:
        raise Abandon(f"server unreachable: {exc}") from exc
    if r.status_code >= 500:
        raise Abandon(f"server error {r.status_code} on {name}")
    if r.status_code >= 400:
        # 4xx is about this record (empty text, bad shape), not the server.
        raise ValueError(f"rejected {r.status_code}: {r.text[:200]}")
    return r.json()


def run(args: argparse.Namespace) -> None:
    global _failed
    src = Path(args.src).expanduser()
    ledger_path = Path(args.ledger).expanduser()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)

    fh = os.fdopen(
        os.open(ledger_path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "r+"
    )
    try:
        # Whole pass under one exclusive lock: an overlapping fire exits 0
        # rather than double-posting. Same idiom as both upstream stages.
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EACCES):
                return
            raise

        done = read_ledger(fh)
        eligible = [n for n in scan(src) if n not in done]
        if len(eligible) > args.max_files:
            # Never truncate silently: a capped backlog must be visible.
            log("info", "backlog_capped", deferred=len(eligible) - args.max_files)
            eligible = eligible[: args.max_files]
        if not eligible:
            return  # a quiet pass touches neither the network nor the log

        with httpx.Client(base_url=args.server, timeout=30.0) as client:
            for name in eligible:
                record = load_transcript(src / name)
                if record is None:
                    # No ledger entry: a file that gets fixed is picked up
                    # on the next pass rather than being written off.
                    _failed = True
                    continue
                if args.dry_run:
                    log("info", "ingested", file=name, dry_run=True)
                    continue
                try:
                    result = post(client, record, name)
                except ValueError as exc:
                    log("warn", "rejected", file=name, error=str(exc))
                    _failed = True
                    continue
                # Ledger entry only after the POST landed, so a crash
                # mid-pass leaves the file eligible rather than skipped.
                fh.write(name + "\n")
                fh.flush()
                os.fsync(fh.fileno())
                log(
                    "info", "ingested", file=name, id=result.get("id"),
                    duplicate=bool(result.get("duplicate")),
                    chars=len(str(record.get("text", ""))),
                )
    finally:
        fh.close()


def main() -> int:
    from localai.client import get_server_url
    from localai.config import load_config

    try:
        data_dir = Path(load_config().data_logging.dir).expanduser()
    except Exception:
        data_dir = Path("~/.local/share/localai/data").expanduser()

    ap = argparse.ArgumentParser(
        description="Ingest voice-memo transcripts into the LocalAI inbox."
    )
    ap.add_argument("--src", default=str(DEFAULT_SRC),
                    help=f"transcript directory (default: {DEFAULT_SRC})")
    ap.add_argument("--server", default=get_server_url() or "http://127.0.0.1:8765")
    ap.add_argument("--ledger", default=str(data_dir / LEDGER_NAME))
    ap.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES,
                    help="cap per pass; the remainder is logged, not dropped")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        run(args)
    except Abandon as exc:
        log("error", "pass_abandoned", error=str(exc))
        return 1
    except Exception as exc:  # noqa: BLE001 - a fatal pass error, reported not raised
        log("error", "error", error=str(exc))
        return 1
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
