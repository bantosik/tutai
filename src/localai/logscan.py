"""`localai-logscan` — surface unexpected errors in the agent logs.

The problem this solves: `/tmp/localai-app.log` reached 8.8 MB, one third of
it a single repeated failure, and the three tracebacks that actually mattered
were invisible inside it. Tailing does not help — the interesting lines are
rarely the last ones.

So this tool inverts the usual approach. Instead of matching known-bad
patterns, it *normalises every line into a shape*, subtracts the shapes known
to be benign, and shows what is left. Anything genuinely new therefore shows
up without anyone having predicted it, which is the point: the failures worth
catching are the ones nobody wrote a pattern for.

    localai-logscan                # everything currently in the logs
    localai-logscan --since-last   # only what is new since the last run
    localai-logscan --all-shapes   # include benign shapes, with counts

Run it from time to time, and after anything odd.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from collections.abc import Sequence
from pathlib import Path

DEFAULT_LOGS = [
    Path("/tmp/localai-app.log"),
    Path("/tmp/localai-server.err.log"),
    Path("/tmp/localai-server.out.log"),
    Path("/tmp/localai-dispatch.log"),
    Path("/tmp/localai-ocr.log"),
    # The voice-memo pipeline (projects/vmfetch) keeps the best records in
    # the system and was read by nothing here. Its own PIPELINE.md notes
    # that a clean pass writes nothing, so absence of lines is not health —
    # `localai-doctor` and /status read launchd's run counter for that.
    Path("~/Library/Logs/vmpipeline.log").expanduser(),
]

STATE_PATH = Path("~/.local/share/localai/logscan-state.json").expanduser()

# A shape repeated more than this many times is reported as a loop rather
# than as N separate findings — the signal is "this is repeating", not the
# individual occurrences.
LOOP_THRESHOLD = 20

# Lines that are normal operation. Each entry needs a reason: an allowlist
# nobody can audit becomes a way to hide real failures.
BENIGN = [
    (r"^\[timing\]", "per-phase timing instrumentation; emitted constantly by design"),
    (r"^\[wake\] score=", "wake-word near-miss scores; logged deliberately for threshold tuning"),
    (r"^\[wake\] wake fired", "normal wake-word activation"),
    (r"^\[wake\] wake suppressed \(cooldown\)", "documented anti-retrigger behaviour"),
    (r"^\[icon\] state=", "menu-bar icon state transitions"),
    (r"^\[skills\] (loaded|inactive)", "skill registry startup summary"),
    (r"^INFO:", "uvicorn/py logging at INFO"),
    (r'^\S+ - - \[.*\] "(GET|POST)', "uvicorn access log"),
    (
        r"not reachable .*retrying with backoff",
        "menu app starts before the server; the retry loop is the designed handling",
    ),
    (r"^\[wake\] (finalize|prefix=)", "per-utterance capture diagnostics; one per command"),
    (r"^\[skills\.classify\]", "intent classification result; one per command"),
    (r"^\[dispatch\]", "per-action dispatcher trace"),
    (r"^osascript rc=0", "successful AppleScript dispatch"),
    (r"^Fetching \d+ files:", "huggingface_hub download progress bar"),
    (r"^Using server https?://", "CLI banner naming the server it will call"),
    (r"^Copied to clipboard\.$", "CLI success message"),
    (r"^\s*$", "blank lines"),
    (
        r'^\{.*"level":\s*"info"',
        "vmpipeline JSONL: level-info lines are routine by definition — the "
        "same rule _ROUTINE_LEVELS applies to logging-module lines. Levels "
        "warn and error still surface, so a new info event cannot become "
        "noise and a new failure cannot be hidden by adding a pattern here",
    ),
]

_BENIGN_RE = [(re.compile(p), why) for p, why in BENIGN]

# Log lines carry a leading timestamp when they come through the `logging`
# module (see _configure_logging in __main__.py / server_main.py) and none
# when they are raw prints like `[wake] …`. Stripping it before matching lets
# every BENIGN pattern anchor with `^` regardless of which route a line took —
# otherwise adding timestamps would silently disable the whole allowlist.
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[.,]?\d*\s*"
    r"(\[(?P<level>\w+)\]\s*)?"   # optional [LEVEL]
    r"([\w.]+:\s*)?"              # optional logger name
)

# Levels that are informational by definition. Anything actually wrong is
# logged at WARNING or above (logger.exception logs at ERROR), so filtering
# these is not the same as filtering failures — and it is the level, not the
# message text, that decides, so no new INFO message can quietly slip past.
_ROUTINE_LEVELS = {"DEBUG", "INFO"}


def strip_timestamp(line: str) -> str:
    return _TIMESTAMP_RE.sub("", line)


def log_level(line: str) -> str | None:
    """The `[LEVEL]` of a line emitted through the logging module, if any."""
    m = _TIMESTAMP_RE.match(line)
    return m.group("level") if m else None

# Normalisation: collapse the parts that vary per-occurrence so that repeats
# of the same event land in one bucket.
_SUBS = [
    (re.compile(r"0x[0-9a-fA-F]+"), "<hex>"),
    (re.compile(r"/[\w./@+-]{8,}"), "<path>"),
    (re.compile(r"\b\d+\.\d+\b"), "<float>"),
    (re.compile(r"\b\d+\b"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def _json_shape(line: str) -> str | None:
    """`stage level event` for a JSONL event line, else None."""
    if not line.startswith("{"):
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    if not isinstance(entry, dict) or "event" not in entry:
        return None
    return " ".join(str(entry.get(k, "?")) for k in ("stage", "level", "event"))


def normalise(line: str) -> str:
    """Collapse a log line to its shape.

    A JSON object carrying an `event` — the voice-memo pipeline emits one
    per line — is shaped by `stage level event` alone. What varies in
    those lines is a filename and an error string, and the substitutions
    below do not collapse either (a recording is named
    `20250320 223714-9769F1AA.m4a`, which matches neither `<n>` nor
    `<hex>`). Without this, one broken recording retried three times
    reads as three unrelated problems instead of one with a count.
    """
    s = strip_timestamp(line.rstrip("\n"))
    shape = _json_shape(s)
    if shape is not None:
        return shape
    for pattern, repl in _SUBS:
        s = pattern.sub(repl, s)
    return s.strip()


def is_benign(line: str) -> bool:
    level = log_level(line)
    if level and level.upper() in _ROUTINE_LEVELS:
        return True
    return any(p.search(strip_timestamp(line)) for p, _ in _BENIGN_RE)


@dataclass
class Finding:
    kind: str  # "traceback" | "loop" | "unknown"
    shape: str
    count: int
    sample: str

    def render(self) -> str:
        head = {"traceback": "TRACEBACK", "loop": "REPEATING", "unknown": "UNEXPECTED"}[self.kind]
        n = f" ×{self.count}" if self.count > 1 else ""
        return f"[{head}{n}] {self.sample.strip()}"


@dataclass
class Findings:
    tracebacks: list[Finding] = field(default_factory=list)
    loops: list[Finding] = field(default_factory=list)
    unknown: list[Finding] = field(default_factory=list)
    benign_counts: dict[str, int] = field(default_factory=dict)
    lines_scanned: int = 0

    @property
    def total(self) -> int:
        return len(self.tracebacks) + len(self.loops) + len(self.unknown)


def scan(lines: Sequence[str]) -> Findings:
    """Group log lines into findings. Pure — no filesystem, no clock."""
    out = Findings(lines_scanned=len(lines))

    # Pass 1: pull out Python tracebacks whole, keyed by their final line
    # (the exception type + message), which is what identifies the failure.
    traceback_counts: dict[str, tuple[int, str]] = {}
    consumed: set[int] = set()
    i = 0
    while i < len(lines):
        if lines[i].startswith("Traceback (most recent call last):"):
            j = i + 1
            last = ""
            while j < len(lines):
                consumed.add(j)
                stripped = lines[j].rstrip("\n")
                # The exception line is the first non-indented, non-empty
                # line after the frames.
                if stripped and not stripped[0].isspace() and not stripped.startswith("  "):
                    last = stripped
                    break
                j += 1
            consumed.add(i)
            shape = normalise(last) or "<unterminated traceback>"
            count, sample = traceback_counts.get(shape, (0, last))
            traceback_counts[shape] = (count + 1, sample)
            i = j + 1
            continue
        i += 1

    for shape, (count, sample) in traceback_counts.items():
        out.tracebacks.append(Finding("traceback", shape, count, sample))

    # Pass 2: everything else, bucketed by shape.
    shapes: dict[str, tuple[int, str]] = {}
    for idx, line in enumerate(lines):
        if idx in consumed:
            continue
        raw = line.rstrip("\n")
        if not raw.strip():
            continue
        if is_benign(raw):
            shape = normalise(raw)
            out.benign_counts[shape] = out.benign_counts.get(shape, 0) + 1
            continue
        shape = normalise(raw)
        count, sample = shapes.get(shape, (0, raw))
        shapes[shape] = (count + 1, sample)

    for shape, (count, sample) in shapes.items():
        kind = "loop" if count > LOOP_THRESHOLD else "unknown"
        target = out.loops if kind == "loop" else out.unknown
        target.append(Finding(kind, shape, count, sample))

    out.tracebacks.sort(key=lambda f: -f.count)
    out.loops.sort(key=lambda f: -f.count)
    out.unknown.sort(key=lambda f: -f.count)
    return out


# ── offsets ──────────────────────────────────────────────────────────────

def load_state() -> dict[str, int]:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, int]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2))


def read_lines(path: Path, offset: int = 0) -> tuple[list[str], int]:
    """Lines from `offset` onward, plus the new offset.

    A file smaller than the stored offset was truncated or rotated, so it is
    re-read from the start rather than silently skipped.
    """
    if not path.exists():
        return [], 0
    size = path.stat().st_size
    if offset > size:
        offset = 0
    with path.open("r", encoding="utf-8", errors="replace") as f:
        f.seek(offset)
        return f.read().splitlines(), size


def main() -> None:
    ap = argparse.ArgumentParser(description="Find unexpected errors in the LocalAI logs.")
    ap.add_argument(
        "--since-last",
        action="store_true",
        help="only scan what is new since the previous --since-last run",
    )
    ap.add_argument(
        "--all-shapes",
        action="store_true",
        help="also list the benign shapes that were filtered out, with counts",
    )
    ap.add_argument("logs", nargs="*", type=Path, help="log files (default: the agent logs)")
    args = ap.parse_args()

    paths = args.logs or DEFAULT_LOGS
    state = load_state() if args.since_last else {}
    new_state = dict(state)

    any_findings = False
    for path in paths:
        lines, offset = read_lines(path, state.get(str(path), 0))
        new_state[str(path)] = offset
        if not lines:
            continue
        f = scan(lines)
        if f.total == 0 and not args.all_shapes:
            continue
        any_findings = any_findings or f.total > 0
        print(f"\n══ {path} ({f.lines_scanned} lines scanned) ══")
        for finding in f.tracebacks + f.loops + f.unknown:
            print("  " + finding.render())
        if args.all_shapes and f.benign_counts:
            print("  ── filtered as benign ──")
            for shape, count in sorted(f.benign_counts.items(), key=lambda kv: -kv[1]):
                print(f"  [benign ×{count}] {shape[:110]}")

    if args.since_last:
        save_state(new_state)

    print()
    if not any_findings:
        scope = "since last run" if args.since_last else "in the logs"
        print(f"✓ nothing unexpected {scope}")
    else:
        print("Review the findings above. To silence one that is genuinely normal,")
        print("add it to BENIGN in src/localai/logscan.py — with a reason.")


if __name__ == "__main__":
    main()
