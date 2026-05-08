#!/usr/bin/env bash
# Remove the LocalAI menu-bar LaunchAgent.

set -euo pipefail

LABEL="com.localai.menubar"
DOMAIN="gui/$(id -u)"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"

launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true

if [ -f "$PLIST_PATH" ]; then
    rm "$PLIST_PATH"
    echo "✓ Removed $PLIST_PATH"
else
    echo "  (no plist at $PLIST_PATH — nothing to remove)"
fi

# Best-effort kill of any straggler running outside launchd's tracking.
pkill -f "python -m localai" 2>/dev/null || true

echo "✓ Menu bar agent uninstalled."
