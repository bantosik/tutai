#!/usr/bin/env python3
"""PostToolUse(Edit|Write): pyright on just the file that changed (~0.7s).

Reports only errors *beyond* that file's entry in typing-baseline.json, so it
stays quiet about the type errors the ratchet already tolerates (third-party
friction with llama-cpp, mlx-whisper, silero) and speaks up only about
something newly introduced. Same semantics as scripts/typecheck.py enforces
in CI, applied to one file.

Advisory: always exits 0, never blocks.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return 0

    tool_input = payload.get("tool_input") or {}
    tool_response = payload.get("tool_response") or {}
    target = tool_input.get("file_path") or tool_response.get("filePath")
    if not target or not target.endswith(".py"):
        return 0

    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
    pyright = root / ".venv" / "bin" / "pyright"
    if not pyright.exists() or not Path(target).is_file():
        return 0

    try:
        proc = subprocess.run(
            [str(pyright), "--outputjson", target],
            capture_output=True,
            text=True,
            timeout=60,
        )
        diagnostics = json.loads(proc.stdout).get("generalDiagnostics", [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0

    errors = [d for d in diagnostics if d.get("severity") == "error"]
    if not errors:
        return 0

    rel = os.path.relpath(target, root)
    try:
        baseline = json.loads((root / "typing-baseline.json").read_text())
        allowed = baseline.get(rel, 0)
    except (OSError, ValueError):
        allowed = 0

    if len(errors) <= allowed:
        return 0  # known debt only; the ratchet already tolerates this

    lines = [
        f"  {rel}:{e['range']['start']['line'] + 1}  "
        f"{e.get('rule', '?')}: {e['message'].splitlines()[0]}"
        for e in errors
    ]
    json.dump(
        {
            "systemMessage": f"pyright: new type error in {rel}",
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": (
                    f"pyright found {len(errors)} error(s) in the file you just "
                    f"edited (typing-baseline.json allows {allowed}):\n"
                    + "\n".join(lines)
                ),
            },
        },
        sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
