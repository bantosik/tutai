#!/usr/bin/env bash
# PostToolUse(Edit|Write): say which LaunchAgent this change needs restarted.
#
# The restart matrix used to live only as a prose table in CLAUDE.md, executed
# by hand — and a skipped restart is indistinguishable from "my change didn't
# work". scripts/which_agents.py is the single source of truth; this hook and
# scripts/deploy.sh both read it.
#
# Advisory only: always exits 0 and never blocks.

set -uo pipefail

f="$(jq -r '.tool_input.file_path // .tool_response.filePath // empty' 2>/dev/null)"
[ -n "$f" ] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
py="$root/.venv/bin/python"
[ -x "$py" ] || exit 0

cmds="$("$py" "$root/scripts/which_agents.py" --commands "$f" 2>/dev/null)" || exit 0
[ -n "$cmds" ] || exit 0

jq -n --arg f "$(basename "$f")" --arg cmds "$cmds" '{
  systemMessage: ($f + " needs an agent restart to take effect"),
  hookSpecificOutput: {
    hookEventName: "PostToolUse",
    additionalContext: ("Editing " + $f + " does not take effect until the affected LaunchAgent is restarted:\n" + $cmds + "\nOr run scripts/deploy.sh, which restarts what changed and then verifies with localai-doctor.")
  }
}'
