#!/usr/bin/env bash
# Fast development check — run this constantly.
#
# Target: under ~5s. Lints and runs everything except tests marked `slow`
# (real subprocesses, sleeps). For the complete gate that CI runs, use
# scripts/ci.sh instead.
#
# With no arguments it checks the whole tree. With file paths, it lints only
# those files and skips the test suite — that is the form the Claude Code
# PostToolUse hook uses for instant per-edit feedback.
#
#   scripts/check.sh                        # full fast pass
#   scripts/check.sh src/localai/app.py     # lint one file (~100ms)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

# Prefer the venv tools; fall back to whatever is on PATH (CI installs
# straight into the job's Python).
RUFF="$PROJECT_ROOT/.venv/bin/ruff"
PYTEST="$PROJECT_ROOT/.venv/bin/python -m pytest"
[ -x "$RUFF" ] || RUFF="ruff"
[ -x "$PROJECT_ROOT/.venv/bin/python" ] || PYTEST="python -m pytest"

if [ "$#" -gt 0 ]; then
    # Per-file mode: lint only what changed. No tests — the Stop hook runs
    # the full fast pass at end of turn.
    $RUFF check "$@"
    exit 0
fi

echo "── ruff ─────────────────────────────────────────────────────────────"
$RUFF check .

echo "── pytest (excluding slow) ──────────────────────────────────────────"
$PYTEST -m "not slow"

echo "✓ fast checks passed"
