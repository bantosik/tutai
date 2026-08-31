#!/bin/bash
set -euo pipefail

# launchd already gave us HOME, PATH, LOCALAI_OUTPUT_DIR from the plist
ANTHROPIC_API_KEY="$(security find-generic-password -a "$(id -un)" -s ANTHROPIC_API_KEY -w)"
export ANTHROPIC_API_KEY

exec /Users/you/projects/localai/.venv/LocalAI.app/Contents/MacOS/LocalAI \
     /Users/you/projects/localai/.venv/bin/localai-server \
     --host 127.0.0.1 \
     --port 8765