#!/usr/bin/env bash
# Install LocalAI as two per-user launchd LaunchAgents: server + menu bar.
#
# Idempotent — safe to re-run after pulling new code or editing config.
# It rewrites the plist with the current paths, then bootouts + bootstraps
# + kickstarts the agent so the new code is picked up immediately.
#
# Pairs with scripts/uninstall.sh.
#
# The menu-bar plist is rewritten every time. The server plist
# (com.localai.server, which runs run-localai.sh) is written only when there
# is none, so environment variables added to it by hand survive a re-run.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# TCC-scoped interpreter bundle (own code-sign identity + Info.plist —
# see make-scoped-python.sh's header for why the plain venv python
# won't do for Accessibility/Microphone).
VENV_PYTHON="$PROJECT_ROOT/.venv/LocalAI.app/Contents/MacOS/LocalAI"
LABEL="com.localai.menubar"
DOMAIN="gui/$(id -u)"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"

if [ ! -x "$PROJECT_ROOT/.venv/bin/python" ]; then
    echo "ERROR: $PROJECT_ROOT/.venv/bin/python not found." >&2
    echo "       Run 'uv venv && uv sync' in $PROJECT_ROOT first." >&2
    exit 1
fi

"$SCRIPT_DIR/make-scoped-python.sh"

mkdir -p "$HOME/Library/LaunchAgents"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>${VENV_PYTHON}</string>
        <string>-m</string>
        <string>localai</string>
    </array>

    <key>WorkingDirectory</key>
    <string>${PROJECT_ROOT}</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key>
        <string>${HOME}</string>
        <key>PATH</key>
        <string>${PROJECT_ROOT}/.venv/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
        <key>LOCALAI_SERVER</key>
        <string>http://127.0.0.1:8765</string>
    </dict>

    <!-- Launch automatically when the user logs in. -->
    <key>RunAtLoad</key>
    <true/>

    <!-- Respawn on non-zero exit (e.g. crash) but NOT on a clean exit
         (so the menu's Quit button actually quits and stays quit). -->
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>

    <!-- Don't relaunch faster than this — gives time to run interactively
         during development without launchd fighting you. -->
    <key>ThrottleInterval</key>
    <integer>10</integer>

    <!-- Same log file the manual 'python -m localai > /tmp/localai-app.log'
         workflow uses, so debugging looks the same regardless of how it
         was launched. -->
    <key>StandardOutPath</key>
    <string>/tmp/localai-app.log</string>

    <key>StandardErrorPath</key>
    <string>/tmp/localai-app.log</string>
</dict>
</plist>
EOF

# Truncate the agent log. launchd appends forever and never rotates, so a
# fresh install would otherwise inherit every past run's output — including
# old crash loops, which then look current to anyone reading the tail.
: > /tmp/localai-app.log 2>/dev/null || true

SERVER_LABEL="com.localai.server"
SERVER_PLIST="$HOME/Library/LaunchAgents/${SERVER_LABEL}.plist"
if [ ! -f "$SERVER_PLIST" ]; then
    mkdir -p "$PROJECT_ROOT/output"
    cat > "$SERVER_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${SERVER_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${PROJECT_ROOT}/run-localai.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${PROJECT_ROOT}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key>
        <string>${HOME}</string>
        <key>LOCALAI_OUTPUT_DIR</key>
        <string>${PROJECT_ROOT}/output</string>
        <key>PATH</key>
        <string>${PROJECT_ROOT}/.venv/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/localai-server.out.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/localai-server.err.log</string>
</dict>
</plist>
EOF
    echo "✓ Wrote $SERVER_PLIST"
fi
if ! launchctl print "${DOMAIN}/${SERVER_LABEL}" >/dev/null 2>&1; then
    launchctl bootstrap "${DOMAIN}" "$SERVER_PLIST"
fi
# The first start may have to download Whisper (~1.6 GB) before it answers.
echo "Waiting for the server (the first start can take several minutes)…"
for _ in $(seq 1 300); do
    curl -sf -m 2 http://127.0.0.1:8765/health >/dev/null && break
    sleep 2
done

# Reload: bootout returns non-zero when the agent isn't currently loaded,
# which is fine on a first-time install — silence it.
launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "${DOMAIN}" "$PLIST_PATH"
launchctl kickstart -k "${DOMAIN}/${LABEL}"

# Verify rather than assume. A kickstart "succeeds" even when the process
# dies immediately and launchd respawns it forever — that exact failure went
# unnoticed for twelve days after a `brew upgrade python`.
echo
echo "── verifying ────────────────────────────────────────────────────────"
sleep 3
if ! "$PROJECT_ROOT/.venv/bin/python" -m localai.doctor; then
    echo
    echo "✗ Install completed but the health check failed — see above." >&2
    exit 1
fi

cat <<EOF

✓ Installed: $PLIST_PATH
✓ The menu bar app will launch at every login (and is starting now).

Useful commands (full list in CLAUDE.md):
  Restart:    launchctl kickstart -k ${DOMAIN}/${LABEL}
  Stop:       launchctl bootout ${DOMAIN}/${LABEL}
  Status:     launchctl print ${DOMAIN}/${LABEL} | head -20
  Logs:       tail -f /tmp/localai-app.log
  Health:     localai-doctor
  Log scan:   localai-logscan --since-last
  Uninstall:  scripts/uninstall.sh
EOF
