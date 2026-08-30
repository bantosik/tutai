#!/usr/bin/env bash
# PostToolUse(Edit|Write): lint just the file that changed.
#
# Reads the hook payload on stdin and lints the touched .py file with ruff
# (~100ms). Catches an unused import or a syntax slip at the moment it is
# introduced, rather than at the end of the turn.
#
# Always exits 0: this is advisory. A lint error is reported as context, not
# as a blocked tool call.

set -uo pipefail

f="$(jq -r '.tool_input.file_path // .tool_response.filePath // empty' 2>/dev/null)"
[ -n "$f" ] || exit 0
case "$f" in
    *.py) ;;
    *) exit 0 ;;
esac

root="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
ruff="$root/.venv/bin/ruff"
[ -x "$ruff" ] || exit 0
[ -f "$f" ] || exit 0

out="$("$ruff" check "$f" 2>&1)" && exit 0

jq -n --arg out "$out" '{
  systemMessage: ("ruff: issues in the file just edited"),
  hookSpecificOutput: {
    hookEventName: "PostToolUse",
    additionalContext: ("ruff check on the file you just edited reported:\n" + $out)
  }
}'
