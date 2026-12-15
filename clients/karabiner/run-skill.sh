#!/bin/bash
# run-skill.sh <skill> <label>: run a LocalAI skill on the clipboard, which
# the Karabiner rule has just filled with ⌘C, and show progress and result.
export LC_CTYPE=UTF-8
skill="$1"
label="$2"
hud="$(dirname "$0")/hud.js"

"$hud" 120 "${label}…" &
busy=$!
disown "$busy"

sleep 0.3 # let the app under the cursor finish the copy
if curl -sf -m 120 -H 'Content-Type: application/json' -d "{\"name\":\"$skill\"}" \
    http://127.0.0.1:8765/skills/run >/dev/null; then
    kill "$busy"
    afplay /System/Library/Sounds/Pop.aiff &
    text="$(pbpaste)"
    # Reading time: 3s plus 1s per 60 characters, at most 15s.
    secs=$((3 + ${#text} / 60))
    "$hud" $((secs > 15 ? 15 : secs)) "$label: gotowe, wynik w schowku (⌘V)" "$text"
else
    kill "$busy"
    afplay /System/Library/Sounds/Basso.aiff &
    "$hud" 6 "$label: nie udało się" "Serwer LocalAI nie odpowiedział albo zwrócił błąd. Sprawdź: make doctor"
    exit 1
fi
