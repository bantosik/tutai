#!/bin/bash
# Open the file whose path is on the clipboard in vim, in a new Ghostty window.
# Takes ~, file:// URLs, quotes, and a trailing :line or :line:column. A
# relative path is looked up in the directories of the open Ghostty terminals,
# the most recently used first.
# `--print` says what would be opened, and opens nothing.
export LC_CTYPE=UTF-8

# Inside the new window. The path arrives as an environment variable, never in
# a command string, so nothing on the clipboard can be run by a shell.
if [ "${1:-}" = "--run" ]; then
    exec vim "+$VIM_LINE" -- "$VIM_FILE"
fi

fail() {
    echo "$1" >&2
    "$(dirname "$0")/hud.js" 5 "Caps + V" "$1"
    exit 1
}

path="$(pbpaste | awk 'NF { print; exit }' | sed -E $'s/^[[:space:]]+//; s/[[:space:]]+$//; s/^["\'`]//; s/["\'`]$//')"
[ -n "$path" ] || fail "The clipboard has no text in it."
case "$path" in
    file://*) path="$(osascript -l JavaScript -e 'function run(a) { return decodeURIComponent(a[0].replace(/^file:\/\/(localhost)?/, "")) }' "$path")" ;;
    "~/"*) path="$HOME/${path#"~/"}" ;;
esac

line=""
if [ ! -e "$path" ] && [[ "$path" =~ ^(.+):([0-9]+)(:[0-9]+)?:?$ ]]; then
    # Greedy match: for a:12:5 the first group may hold "a:12".
    path="${BASH_REMATCH[1]}"
    line="${BASH_REMATCH[2]}"
    if [[ "$path" =~ ^(.+):([0-9]+)$ ]]; then
        path="${BASH_REMATCH[1]}"
        line="${BASH_REMATCH[2]}"
    fi
fi

if [[ "$path" != /* ]]; then
    ghostty="$(pgrep -x ghostty | paste -sd, -)"
    for tty in $(cd /dev && ls -tu $(ps -axo ppid=,tty= |
        awk -v g=",$ghostty," 'index(g, "," $1 ",") && $2 != "??" { print $2 }') 2>/dev/null); do
        while read -r cwd; do
            if [ -f "$cwd/$path" ]; then
                path="$cwd/$path"
                break 2
            fi
        done < <(lsof -a -d cwd -Fn -p "$(ps -t "$tty" -o pid= | tr -d ' ' | paste -sd, -)" 2>/dev/null |
            sed -n 's/^n//p' | sort -u)
    done
fi
[ -f "$path" ] || fail "No such file: $path"

if [ "${1:-}" = "--print" ]; then
    echo "$path${line:+ +$line}"
    exit 0
fi

# A separate Ghostty instance, because the ways to ask the running one are
# closed: macOS refuses AppleScript sent from Karabiner (hardened runtime with
# no apple-events entitlement, so there is not even a prompt), and Ghostty's
# `+new-window` does not exist on macOS. It quits when vim does.
err="$(open -na Ghostty --env VIM_FILE="$path" --env VIM_LINE="${line:-1}" --args \
    --quit-after-last-window-closed=true --window-save-state=never \
    --working-directory="$(dirname "$path")" \
    -e "$(cd "$(dirname "$0")" && pwd)/open-in-vim.sh" --run 2>&1)" || fail "Ghostty: $err"
