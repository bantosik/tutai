#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# launchd already gave us HOME, PATH, LOCALAI_OUTPUT_DIR from the plist.
# The key is optional: without it only `backend: haiku` skills fail. A missing
# Keychain item must not stop the server, because KeepAlive would respawn it
# for ever.
if ANTHROPIC_API_KEY="$(security find-generic-password -a "$(id -un)" -s ANTHROPIC_API_KEY -w 2>/dev/null)"; then
    export ANTHROPIC_API_KEY
else
    unset ANTHROPIC_API_KEY
    echo "run-localai: no ANTHROPIC_API_KEY in the Keychain; haiku skills are off" >&2
fi

exec "$ROOT/.venv/LocalAI.app/Contents/MacOS/LocalAI" \
     "$ROOT/.venv/bin/localai-server" \
     --host 127.0.0.1 \
     --port 8765
