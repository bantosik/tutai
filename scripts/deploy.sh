#!/usr/bin/env bash
# Restart the agents your changes actually affect, then verify they came up.
#
# Replaces the manual read-the-table-in-CLAUDE.md step. The mapping lives in
# scripts/which_agents.py so this script and the Claude Code hook agree.
#
#   scripts/deploy.sh                      # decide from `git status`
#   scripts/deploy.sh src/localai/app.py   # decide from explicit paths
#   scripts/deploy.sh --all                # restart both, unconditionally
#
# Always finishes with localai-doctor: a kickstart that silently crash-loops
# is the failure mode this whole exercise exists to prevent.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

PY="$PROJECT_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="python3"
UID_NUM="$(id -u)"

if [ "${1:-}" = "--all" ]; then
    AGENTS="menubar server"
else
    AGENTS="$("$PY" scripts/which_agents.py "$@")"
fi

if [ -z "$AGENTS" ]; then
    echo "No agent restart needed for these changes."
    exit 0
fi

for agent in $AGENTS; do
    case "$agent" in
        menubar|server)
            label="com.localai.$agent"
            echo "→ restarting $label"
            launchctl kickstart -k "gui/${UID_NUM}/${label}"
            ;;
        streamdeck)
            echo "! Stream Deck plugin changed — this one is manual:"
            echo "    cd clients/streamdeck && npm run pack && \\"
            echo "      open com.localai.registers.streamDeckPlugin"
            ;;
    esac
done

# Agents need a moment to bind their ports and paint the menu bar before a
# health check means anything.
sleep 3

echo
echo "── verifying ────────────────────────────────────────────────────────"
exec "$PY" -m localai.doctor
