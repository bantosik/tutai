#!/usr/bin/env bash
# Stop: run the fast checks so breakage surfaces with the turn summary,
# not after the user has already moved on.
#
# Silent on success. On failure it reports via systemMessage only — it never
# emits decision:"block", which on a Stop hook would put the turn straight
# back into the model and risk a loop.

set -uo pipefail

root="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
[ -x "$root/scripts/check.sh" ] || exit 0

out="$("$root/scripts/check.sh" 2>&1)" && exit 0

# Keep the message short — the tail holds the actual failure.
jq -n --arg out "$(printf '%s' "$out" | tail -n 25)" '{
  systemMessage: ("✗ scripts/check.sh failed:\n" + $out)
}'
