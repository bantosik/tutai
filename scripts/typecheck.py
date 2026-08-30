#!/usr/bin/env python3
"""Run pyright and enforce that type errors never increase.

Why a ratchet instead of a plain gate: a fresh pyright run on this codebase
reports ~30 errors, essentially all of them friction with untyped third-party
libraries (llama-cpp's overloaded stream/non-stream returns, mlx-whisper's
loose dict, silero's SparseTensor). Gating at zero would mean suppressing
them, and a suppression is indistinguishable from a bug that has been hidden.
Gating at "no worse than the baseline" instead means:

  * new code must be clean — a file not in the baseline may have 0 errors
  * existing debt can only shrink — a file's count may never grow
  * fixing something is noticed, and the script tells you to lock it in

    scripts/typecheck.py            # check against the baseline
    scripts/typecheck.py --update   # re-record the baseline after fixing

The baseline lives in typing-baseline.json, checked in, one line per file.
An empty baseline is the goal, not a requirement.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO / "typing-baseline.json"


def run_pyright() -> dict[str, int]:
    """Error count per repo-relative file, from a full pyright run."""
    pyright = REPO / ".venv/bin/pyright"
    cmd = [str(pyright) if pyright.exists() else "pyright", "--outputjson"]
    proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    if not proc.stdout.strip():
        print("pyright produced no output:", proc.stderr.strip(), file=sys.stderr)
        raise SystemExit(2)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print("could not parse pyright output:", proc.stdout[:400], file=sys.stderr)
        raise SystemExit(2) from None

    counts: collections.Counter[str] = collections.Counter()
    for diag in data.get("generalDiagnostics", []):
        if diag.get("severity") != "error":
            continue
        counts[os.path.relpath(diag["file"], REPO)] += 1
    return dict(counts)


def load_baseline() -> dict[str, int]:
    try:
        raw = json.loads(BASELINE_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if k != "//"}


def save_baseline(counts: dict[str, int]) -> None:
    payload = {
        "//": (
            "Per-file pyright error counts this repo currently tolerates. "
            "Enforced by scripts/typecheck.py: counts may shrink, never grow; "
            "a file absent from this list must have zero errors. Regenerate "
            "with scripts/typecheck.py --update after fixing something."
        ),
        **{k: counts[k] for k in sorted(counts)},
    }
    BASELINE_PATH.write_text(json.dumps(payload, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    ap.add_argument(
        "--update",
        action="store_true",
        help="re-record the baseline from the current state",
    )
    args = ap.parse_args()

    counts = run_pyright()
    total = sum(counts.values())

    if args.update:
        save_baseline(counts)
        print(f"✓ baseline updated: {total} error(s) across {len(counts)} file(s)")
        return 0

    baseline = load_baseline()
    regressions: list[tuple[str, int, int]] = []
    improvements: list[tuple[str, int, int]] = []

    for path, n in sorted(counts.items()):
        allowed = baseline.get(path, 0)
        if n > allowed:
            regressions.append((path, allowed, n))
    for path, allowed in sorted(baseline.items()):
        n = counts.get(path, 0)
        if n < allowed:
            improvements.append((path, allowed, n))

    if regressions:
        print("✗ new type errors (run `.venv/bin/pyright <file>` to see them):\n")
        for path, allowed, n in regressions:
            print(f"    {path}: {allowed} allowed, {n} found  (+{n - allowed})")
        print(
            "\n  Fix them, or — if the new errors are unavoidable third-party "
            "friction —\n  record them deliberately with: scripts/typecheck.py --update"
        )
        return 1

    if improvements:
        fixed = sum(a - n for _, a, n in improvements)
        print(f"✓ no new type errors — and {fixed} fewer than the baseline:\n")
        for path, allowed, n in improvements:
            print(f"    {path}: {allowed} → {n}")
        print("\n  Lock that in: scripts/typecheck.py --update")
        return 0

    print(f"✓ no new type errors ({total} known, matching the baseline)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
