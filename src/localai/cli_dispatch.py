"""Intent dispatcher — turns intent JSON into native macOS actions.

Reads JSON on stdin (output of `localai-intent`), routes to:
- AppleScript (Notes, Reminders, Calendar, Messages, Mail, app launch, web search)
- `shortcuts run` (HomeKit, Focus modes, system controls — things AppleScript can't reach)
- macOS notifications + TTS for fallback

Usage:
    echo '{"intent":"note",...}' | localai-dispatch
    localai-transcribe audio.m4a | localai-intent | localai-dispatch

Exit codes:
    0  action dispatched successfully
    1  invalid JSON or other unrecoverable error
    2  unknown intent (notification shown to user)
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from typing import Any


def _osa(script: str) -> tuple[int, str, str]:
    """Run AppleScript via osascript. Returns (returncode, stdout, stderr)."""
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _osa_quote(s: str) -> str:
    """Escape a string for safe embedding in an AppleScript double-quoted literal."""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _notify(title: str, message: str = "") -> None:
    """Show a macOS notification."""
    script = f'display notification "{_osa_quote(message)}" with title "{_osa_quote(title)}"'
    _osa(script)


def _speak(text: str) -> None:
    """Use system `say` (synchronous, fire-and-forget, doesn't need our Piper)."""
    subprocess.run(["say", text], check=False)


def _shortcut_run(name: str, input_text: str = "") -> tuple[int, str]:
    """Invoke a user shortcut by name. Returns (returncode, stdout)."""
    proc = subprocess.run(
        ["shortcuts", "run", name],
        input=input_text,
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout.strip()


# ─── Intent handlers ───────────────────────────────────────────────────────

def handle_note(params: dict[str, Any]) -> str:
    title = str(params.get("title", "Note"))
    body = str(params.get("body", ""))
    script = f'''
    tell application "Notes"
        make new note with properties {{name:"{_osa_quote(title)}", body:"<h2>{_osa_quote(title)}</h2><p>{_osa_quote(body)}</p>"}}
    end tell
    '''
    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Notes failed: {err}")
    return f"Note created: {title}"


def _applescript_date_expr(dt: "datetime") -> str:
    """Build a locale-independent AppleScript expression that yields a date.

    Uses component setters instead of string parsing so it works regardless
    of macOS system locale.
    """
    return (
        f"(my buildDate({dt.year}, {dt.month}, {dt.day}, {dt.hour}, {dt.minute}, {dt.second}))"
    )


_BUILD_DATE_HANDLER = '''
on buildDate(y, m, d, hh, mm, ss)
    set theDate to current date
    set year of theDate to y
    set month of theDate to m
    set day of theDate to d
    set hours of theDate to hh
    set minutes of theDate to mm
    set seconds of theDate to ss
    return theDate
end buildDate
'''


def handle_reminder(params: dict[str, Any]) -> str:
    title = str(params.get("title", "Reminder"))
    when = params.get("datetime")
    dt = None
    if when and isinstance(when, str):
        from datetime import datetime
        try:
            dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError:
            dt = None

    if dt is not None:
        date_expr = _applescript_date_expr(dt)
        script = f'''
        {_BUILD_DATE_HANDLER}
        tell application "Reminders"
            make new reminder with properties {{name:"{_osa_quote(title)}", remind me date:{date_expr}}}
        end tell
        '''
    else:
        script = f'tell application "Reminders" to make new reminder with properties {{name:"{_osa_quote(title)}"}}'

    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Reminders failed: {err}")
    return f"Reminder set: {title}" + (f" @ {when}" if when else "")


def handle_calendar(params: dict[str, Any]) -> str:
    title = str(params.get("title", "Event"))
    when = params.get("datetime")
    duration = int(params.get("duration_minutes", 60))
    location = str(params.get("location") or "")

    if not when:
        raise RuntimeError("Calendar event requires a datetime")

    from datetime import datetime, timedelta
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    end = dt + timedelta(minutes=duration)

    loc_clause = f', location:"{_osa_quote(location)}"' if location else ""
    script = f'''
    {_BUILD_DATE_HANDLER}
    tell application "Calendar"
        tell calendar 1
            make new event with properties {{summary:"{_osa_quote(title)}", start date:{_applescript_date_expr(dt)}, end date:{_applescript_date_expr(end)}{loc_clause}}}
        end tell
    end tell
    '''
    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Calendar failed: {err}")
    return f"Event added: {title} on {dt.isoformat()}"


def handle_message(params: dict[str, Any]) -> str:
    recipient = str(params.get("recipient", ""))
    body = str(params.get("body", ""))
    if not recipient or not body:
        raise RuntimeError("Message needs recipient and body")
    # Open Messages with prefilled chat — safer than auto-sending
    # User confirms with Enter
    script = f'''
    tell application "Messages"
        activate
    end tell
    delay 0.3
    tell application "System Events"
        keystroke "n" using command down
        delay 0.2
        keystroke "{_osa_quote(recipient)}"
        delay 0.3
        keystroke return
        delay 0.3
        keystroke tab
        delay 0.2
        keystroke "{_osa_quote(body)}"
    end tell
    '''
    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Messages failed: {err}")
    return f"Message draft to {recipient}: {body}"


def handle_email(params: dict[str, Any]) -> str:
    to = str(params.get("recipient", ""))
    subject = str(params.get("subject", ""))
    body = str(params.get("body", ""))
    script = f'''
    tell application "Mail"
        set newMsg to make new outgoing message with properties {{subject:"{_osa_quote(subject)}", content:"{_osa_quote(body)}", visible:true}}
        tell newMsg
            make new to recipient at end of to recipients with properties {{address:"{_osa_quote(to)}"}}
        end tell
        activate
    end tell
    '''
    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Mail failed: {err}")
    return f"Email draft to {to}: {subject}"


# Common spoken-name → canonical app-bundle-name aliases.
# Add new entries when you hit one. Lowercase keys.
_APP_ALIASES = {
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "chrome": "Google Chrome",
    "excel": "Microsoft Excel",
    "word": "Microsoft Word",
    "powerpoint": "Microsoft PowerPoint",
    "outlook": "Microsoft Outlook",
    "teams": "Microsoft Teams",
    "calc": "Calculator",
    "kalkulator": "Calculator",
    "przeglądarka": "Safari",
    "poczta": "Mail",
    "kalendarz": "Calendar",
    "muzyka": "Music",
    "ustawienia": "System Settings",
    "ustawienia systemowe": "System Settings",
}


def _find_app_via_spotlight(query: str) -> str | None:
    """Use mdfind (Spotlight) to locate an .app whose display name matches."""
    spotlight_query = (
        f"kMDItemContentType == 'com.apple.application-bundle' && "
        f"kMDItemDisplayName == '*{query}*'cd"
    )
    proc = subprocess.run(
        ["mdfind", spotlight_query],
        capture_output=True,
        text=True,
        timeout=5,
    )
    candidates = [p for p in proc.stdout.strip().splitlines() if p.endswith(".app")]
    if not candidates:
        return None
    # Prefer apps in /Applications over /System or third-party locations
    candidates.sort(key=lambda p: (
        0 if p.startswith("/Applications/") else 1,
        len(p),  # shorter path wins on tie
    ))
    return candidates[0]


def handle_open_app(params: dict[str, Any]) -> str:
    app = str(params.get("app_name", "")).strip()
    if not app:
        raise RuntimeError("open_app needs app_name")

    # 1. Direct open with the spoken name
    rc = subprocess.run(["open", "-a", app], capture_output=True).returncode
    if rc == 0:
        return f"Opened {app}"

    # 2. Alias lookup
    alias = _APP_ALIASES.get(app.lower())
    if alias:
        rc = subprocess.run(["open", "-a", alias], capture_output=True).returncode
        if rc == 0:
            return f"Opened {alias} (alias for '{app}')"

    # 3. Spotlight search fallback
    found = _find_app_via_spotlight(app)
    if found:
        rc = subprocess.run(["open", found], capture_output=True).returncode
        if rc == 0:
            return f"Opened {found} (Spotlight match for '{app}')"

    raise RuntimeError(f"Could not open app: {app}")


def handle_search(params: dict[str, Any]) -> str:
    query = str(params.get("query", ""))
    engine = str(params.get("engine", "web")).lower()
    if engine == "spotlight":
        # Open Spotlight with the query
        script = f'''
        tell application "System Events"
            key code 49 using {{command down}}
            delay 0.2
            keystroke "{_osa_quote(query)}"
        end tell
        '''
        _osa(script)
        return f"Spotlight: {query}"
    else:
        url = f"https://duckduckgo.com/?q={subprocess.run(['python3', '-c', f'import urllib.parse; print(urllib.parse.quote({query!r}))'], capture_output=True, text=True).stdout.strip()}"
        subprocess.run(["open", url])
        return f"Searched web: {query}"


def handle_timer(params: dict[str, Any]) -> str:
    seconds = int(params.get("duration_seconds", 0))
    label = str(params.get("label") or "Timer")
    if seconds <= 0:
        raise RuntimeError("Timer needs positive duration_seconds")
    # macOS doesn't expose system timers via AppleScript. Use shortcuts CLI
    # if user has a "Start Timer" shortcut, else fall back to scheduled notification.
    rc, _ = _shortcut_run("Start Timer", str(seconds))
    if rc == 0:
        return f"Timer started: {seconds}s ({label})"
    # Fallback: detached Python helper that sleeps then fires notification + say.
    # Avoids `bash -c` + f-string interpolation (was vulnerable to shell injection
    # when `label` contained a single quote, since _osa_quote only escapes for
    # AppleScript double-quoted literals).
    notif_script = (
        f'display notification "{_osa_quote(label)} done" '
        f'with title "Timer" sound name "default"'
    )
    say_text = f"{label} timer done"
    helper = (
        "import time, subprocess\n"
        f"time.sleep({seconds})\n"
        f"subprocess.run(['osascript', '-e', {notif_script!r}])\n"
        f"subprocess.run(['say', {say_text!r}])\n"
    )
    subprocess.Popen([sys.executable, "-c", helper], start_new_session=True)
    return f"Timer (background) {seconds}s — {label}"


def handle_speak(params: dict[str, Any]) -> str:
    text = str(params.get("text", ""))
    _speak(text)
    return f"Spoke: {text}"


def handle_unknown(intent: str, english: str) -> str:
    _notify("LocalAI: unknown intent", english or intent)
    return f"Unknown intent: {intent} — {english}"


# ─── Main dispatcher ──────────────────────────────────────────────────────

HANDLERS = {
    "note": handle_note,
    "reminder": handle_reminder,
    "calendar": handle_calendar,
    "message": handle_message,
    "email": handle_email,
    "open_app": handle_open_app,
    "search": handle_search,
    "timer": handle_timer,
    "speak": handle_speak,
}


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-dispatch",
        description="Dispatch intent JSON to native macOS actions.",
    )
    parser.add_argument("json_input", nargs="?", default="", help="Intent JSON. Default: stdin.")
    parser.add_argument("--dry-run", action="store_true", help="Print what would happen, don't act.")
    parser.add_argument("--no-confirm", action="store_true", help="Skip the success notification.")
    args = parser.parse_args()

    raw = args.json_input or (sys.stdin.read() if not sys.stdin.isatty() else "")
    raw = raw.strip()
    if not raw:
        print("Error: no JSON input.", file=sys.stderr)
        return 1

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Invalid JSON: {exc}\nRaw: {raw[:200]}", file=sys.stderr)
        return 1

    intent = data.get("intent", "unknown")
    english = data.get("english", "")
    params = data.get("params", {}) or {}

    print(f"Intent: {intent}", file=sys.stderr)
    print(f"English: {english}", file=sys.stderr)

    if args.dry_run:
        print(f"DRY RUN — would dispatch {intent} with params={params}", file=sys.stderr)
        return 0

    handler = HANDLERS.get(intent)
    if handler is None:
        msg = handle_unknown(intent, english)
        print(msg)
        return 2

    try:
        result = handler(params)
    except Exception as exc:
        _notify("LocalAI: action failed", str(exc))
        print(f"Action failed: {exc}", file=sys.stderr)
        return 1

    print(result)
    if not args.no_confirm:
        _notify("LocalAI", english or result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
