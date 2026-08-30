#!/usr/bin/env bash
# The full gate — run at the end of a work session.
#
# This script IS the CI definition. .github/workflows/ci.yml does nothing but
# check out, install, and call it, so "did I break CI?" is answerable locally
# with certainty rather than by emulation.
#
# Why not run the workflow itself with `act`? act executes jobs in Docker
# Linux containers and there is no macOS container image, so `runs-on:
# macos-latest` cannot be reproduced. This suite genuinely needs macOS —
# rumps/pyobjc, CoreAudio via sounddevice, /System/Library/Sounds, afplay,
# osascript. Inverting the dependency (workflow calls script) makes local and
# CI identical by construction instead of approximately equal.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

RUFF="$PROJECT_ROOT/.venv/bin/ruff"
PY="$PROJECT_ROOT/.venv/bin/python"
[ -x "$RUFF" ] || RUFF="ruff"
[ -x "$PY" ] || PY="python"

fail=0
step() { echo; echo "── $1 ─────────────────────────────────────────────────"; }

step "ruff"
$RUFF check . || fail=1

step "pytest (full suite)"
# No marker filter here: slow and macos tests are part of the gate.
$PY -m pytest || fail=1

step "pyright (type ratchet)"
# Not in check.sh: pyright takes ~3s, which would quadruple the fast loop.
# scripts/typecheck.py fails only on NEW errors — see typing-baseline.json.
$PY "$PROJECT_ROOT/scripts/typecheck.py" || fail=1

step "interpreter bundle linkage"
# The TCC-scoped bundle (.venv/LocalAI.app) hard-links a specific Homebrew
# Cellar path. A `brew upgrade python` that is never followed by
# scripts/install.sh leaves it pointing at a deleted path — both LaunchAgents
# then crash-loop at ThrottleInterval with nothing reporting it. This asserts
# the symptom directly.
#
# Absent on a fresh CI checkout (the bundle is built by install.sh, not by
# pip), so a missing bundle is a skip, not a failure.
EXE="$PROJECT_ROOT/.venv/LocalAI.app/Contents/MacOS/LocalAI"
if [ ! -x "$EXE" ]; then
    echo "− skipped: no bundle at $EXE (built by scripts/install.sh)"
elif ! command -v otool >/dev/null 2>&1; then
    echo "− skipped: otool unavailable (not macOS)"
else
    linkage_ok=1
    while read -r lib; do
        [ -n "$lib" ] || continue
        if [ -f "$lib" ]; then
            echo "✓ $lib"
        else
            echo "✗ MISSING $lib" >&2
            linkage_ok=0
        fi
    done < <(otool -L "$EXE" | grep -o '/opt/homebrew/[^ ]*' || true)
    if [ "$linkage_ok" -eq 0 ]; then
        echo "  → run scripts/install.sh to rebuild the bundle" >&2
        fail=1
    fi
fi

echo
if [ "$fail" -ne 0 ]; then
    echo "✗ CI checks FAILED"
    exit 1
fi
echo "✓ all CI checks passed"
