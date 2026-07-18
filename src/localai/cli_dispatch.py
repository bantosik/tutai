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
import logging
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from datetime import datetime


# Forensic log for every dispatcher invocation. Append-only so multiple Shortcut
# runs leave a trail. Survives reboot if you put it under ~/Library/Logs/, but
# /tmp is fine for active debugging and matches where the server logs live.
_DISPATCH_LOG_PATH = "/tmp/localai-dispatch.log"
_dispatch_logger = logging.getLogger("localai.dispatch")
_dispatch_logger.setLevel(logging.INFO)
if not _dispatch_logger.handlers:
    try:
        _h = logging.FileHandler(_DISPATCH_LOG_PATH)
        _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        _dispatch_logger.addHandler(_h)
    except Exception:
        # Logging must never break dispatch — silently fall back to no-op.
        _dispatch_logger.addHandler(logging.NullHandler())
_dispatch_logger.propagate = False  # don't leak to root → stderr → Shortcut log


def _osa(script: str) -> tuple[int, str, str]:
    """Run AppleScript via osascript. Returns (returncode, stdout, stderr).
    Every call is logged so you can reconstruct exactly what was attempted
    even when the caller (e.g. a Shortcut) discards stderr."""
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
    )
    rc, out, err = proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    snippet = " ⏎ ".join(line.strip() for line in script.splitlines() if line.strip())
    _dispatch_logger.info(
        "osascript rc=%d script=%s | stdout=%r | stderr=%r",
        rc, snippet[:400], out[:200], err[:600],
    )
    return rc, out, err


def _osa_quote(s: str) -> str:
    """Escape a string for safe embedding in an AppleScript double-quoted literal."""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _str_param(params: dict, key: str, default: str = "") -> str:
    """Coerce a param to str, treating JSON `null` (Python None) as missing.
    The LLM frequently emits `"key": null` for unknown fields, which would
    otherwise become the literal string 'None' (creating notes named 'None',
    sending to recipient 'None', etc.)."""
    val = params.get(key)
    return default if val is None else str(val)


def _int_param(params: dict, key: str, default: int) -> int:
    """Coerce a param to int, treating None / empty / non-numeric as missing.
    Critical for fields like duration_minutes where the LLM sometimes emits
    `null` instead of a number — `int(None)` raises TypeError."""
    val = params.get(key)
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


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
    title = _str_param(params, "title", "Note")
    body = _str_param(params, "body", "")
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
    title = _str_param(params, "title", "Reminder")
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


_CAL_NAMES_CACHE: list[str] | None = None


def _list_calendar_names() -> list[str]:
    """Cached read of every Apple Calendar name. Used for fuzzy match + diagnostics."""
    global _CAL_NAMES_CACHE
    if _CAL_NAMES_CACHE is not None:
        return _CAL_NAMES_CACHE
    rc, out, _ = _osa('tell application "Calendar" to get name of every calendar')
    if rc != 0:
        _CAL_NAMES_CACHE = []
    else:
        _CAL_NAMES_CACHE = [n.strip() for n in out.split(",") if n.strip()]
    return _CAL_NAMES_CACHE


def _normalize(name: str) -> str:
    """Normalize a calendar name for fuzzy matching: lowercase, strip whitespace,
    treat 'plus' and '+' as equivalent. Tolerates Whisper / LLM phrasing drift."""
    s = name.strip().lower()
    s = s.replace("+", " plus ")
    s = " ".join(s.split())  # collapse repeated whitespace
    return s


def _resolve_calendar(requested: str) -> str | None:
    """Try to match `requested` to one of the user's calendars.
    Returns the canonical name (with original casing/whitespace) or None.
    Strategy: exact → normalized exact → normalized prefix."""
    cals = _list_calendar_names()
    if not cals:
        return requested  # fall through; AppleScript will error and we'll show
    if requested in cals:
        return requested
    target = _normalize(requested)
    norm_map = {_normalize(c): c for c in cals}
    if target in norm_map:
        return norm_map[target]
    # Prefix match — "Tango" → "Tango + ćwiczenia"
    candidates = [orig for norm, orig in norm_map.items() if norm.startswith(target)]
    if len(candidates) == 1:
        return candidates[0]
    # Substring contains — last-ditch
    candidates = [orig for norm, orig in norm_map.items() if target in norm]
    if len(candidates) == 1:
        return candidates[0]
    return None


def handle_calendar(params: dict[str, Any]) -> str:
    title = _str_param(params, "title", "Event")
    when = params.get("datetime")
    duration = _int_param(params, "duration_minutes", 60)
    location = _str_param(params, "location", "")
    calendar_name = _str_param(params, "calendar", "")

    if not when:
        raise RuntimeError("Calendar event requires a datetime")

    from datetime import datetime, timedelta
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    end = dt + timedelta(minutes=duration)

    loc_clause = f', location:"{_osa_quote(location)}"' if location else ""

    # Resolve calendar name with tolerance for whitespace / "plus" vs "+" /
    # case differences. The user's "Tango + ćwiczenia " has a trailing space;
    # the LLM might emit "tango plus ćwiczenia" or just "Tango".
    if calendar_name:
        resolved = _resolve_calendar(calendar_name)
        if resolved is None:
            # The LLM emitted a name that doesn't match any real calendar.
            # Most often this is an STT/LLM hallucination of the trigger
            # phrase itself ("kandarza", "the calendar", "default"). Rather
            # than failing the whole flow, fall back to the default calendar
            # and log loudly so the artifact is auditable.
            available = ", ".join(_list_calendar_names()[:15]) or "(none)"
            _dispatch_logger.warning(
                "calendar name %r did not match any user calendar; "
                "falling back to default. Available: %s",
                calendar_name, available,
            )
            cal_target = "calendar 1"
            target_label = f"default (fallback from unmatched {calendar_name!r})"
        else:
            cal_target = f'first calendar whose name is "{_osa_quote(resolved)}"'
            target_label = resolved if resolved == calendar_name else f"{resolved!r} (matched from {calendar_name!r})"
    else:
        cal_target = "calendar 1"
        target_label = "default"

    script = f'''
    {_BUILD_DATE_HANDLER}
    tell application "Calendar"
        tell ({cal_target})
            make new event with properties {{summary:"{_osa_quote(title)}", start date:{_applescript_date_expr(dt)}, end date:{_applescript_date_expr(end)}{loc_clause}}}
        end tell
    end tell
    '''
    rc, out, err = _osa(script)
    if rc != 0:
        raise RuntimeError(f"Calendar failed: {err}")
    return f"Event added: {title} on {dt.isoformat()} ({duration}min, in {target_label})"


def handle_message(params: dict[str, Any]) -> str:
    recipient = _str_param(params, "recipient", "")
    body = _str_param(params, "body", "")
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
    to = _str_param(params, "recipient", "")
    subject = _str_param(params, "subject", "")
    body = _str_param(params, "body", "")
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


# ─── App launching ────────────────────────────────────────────────────────
# The spoken app name (any language, possibly a Whisper mishearing) is
# resolved against the list of actually-installed apps by the small LLM
# (`llm_intent_fast_model`, same gemma the server uses for /intent_fast)
# with an oMLX `choice` structured-output constraint — the model can only
# answer with an installed app's name, or NONE. This replaces the old
# hardcoded alias tables (spoken name → bundle id / canonical name), which
# covered a fixed set of apps and broke for anything unlisted.
#
# Launching by full bundle path (`open /System/Applications/Notes.app`)
# works for built-in apps in every locale, so the bundle-id table the old
# approach needed is obsolete too.

_APP_DIRS = (
    "/Applications",
    "/Applications/Utilities",
    "/System/Applications",
    "/System/Applications/Utilities",
    "~/Applications",
)


def _installed_apps() -> dict[str, str]:
    """Map app name (bundle basename, no .app) → full bundle path for every
    installed app. Sorted by name so the LLM prompt is byte-identical across
    calls, letting the inference server reuse its prefix KV cache. On name
    collisions the earlier _APP_DIRS entry wins (/Applications preferred)."""
    apps: dict[str, str] = {}
    for d in _APP_DIRS:
        root = Path(d).expanduser()
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.suffix == ".app" and not p.name.startswith("."):
                apps.setdefault(p.stem, str(p))
    return dict(sorted(apps.items()))


_APP_SELECT_SYSTEM_TEMPLATE = """\
You match a spoken request to launch an application against the list of \
applications actually installed on this Mac. The user may speak Polish, \
English, or Spanish; the spoken name may be a translation of the real app \
name or a speech-to-text mishearing of it (e.g. "dyktofon" → VoiceMemos, \
"przeglądarka" → Safari, "kalkulator" → Calculator, "ustawienia" → System \
Settings).

Reply with EXACTLY one name from the list, or NONE if no installed \
application plausibly matches. When several names differ only by a suffix \
(e.g. "Google Chrome" and "Google Chrome 2"), prefer the plain name \
without the suffix.

Installed applications:
{app_list}"""


def _select_app_llm(spoken: str, app_names: list[str]) -> str | None:
    """Ask the small LLM which installed app the user meant. The `choice`
    constraint guarantees the reply is one of the installed names or NONE.
    Returns None when no fast model is configured or the model says NONE;
    raises on transport/HTTP errors (caller degrades to `open -a`)."""
    import httpx

    from localai.config import load_config
    from localai.llm_remote import resolve_llm_backend, strip_chat_end_tokens
    from localai.timing import measure

    models_config = load_config().models
    model = models_config.llm_intent_fast_model.strip()
    if not model:
        return None
    ep = resolve_llm_backend(models_config)
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    app_list = "\n".join(f"- {name}" for name in app_names)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _APP_SELECT_SYSTEM_TEMPLATE.format(app_list=app_list)},
            {"role": "user", "content": spoken},
        ],
        "max_tokens": 32,
        "temperature": 0.0,
        "structured_outputs": {"choice": [*app_names, "NONE"]},
    }
    with measure("open_app.select", model=model, candidates=len(app_names)) as m:
        r = httpx.post(ep.chat_url, json=body, headers=headers, timeout=15.0)
        r.raise_for_status()
        choice = strip_chat_end_tokens(r.json()["choices"][0]["message"]["content"])
        m["choice"] = choice
    _dispatch_logger.info("open_app LLM select: spoken=%r → %r", spoken, choice)
    return choice if choice in app_names else None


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
    app = _str_param(params, "app_name", "").strip()
    if not app:
        raise RuntimeError("open_app needs app_name")

    key = app.lower()
    apps = _installed_apps()

    # 1. Exact (case-insensitive) match against installed apps — the user
    # said the app's real name, no LLM round-trip needed.
    chosen = next((name for name in apps if name.lower() == key), None)

    # 2. Small-LLM selection over the installed list: translations, Polish
    # inflections, and Whisper mishearings all resolve against what is
    # actually installed instead of a hardcoded alias table.
    if chosen is None and apps:
        try:
            chosen = _select_app_llm(app, list(apps))
        except Exception as exc:
            _dispatch_logger.warning("open_app LLM select failed: %s", exc)

    if chosen is not None:
        rc = subprocess.run(["open", apps[chosen]], capture_output=True).returncode
        if rc == 0:
            if chosen.lower() == key:
                return f"Opened {chosen}"
            return f"Opened {chosen} (match for '{app}')"

    # 3. LLM unavailable or said NONE — try the spoken name directly
    # (works when LaunchServices knows the app under that name).
    rc = subprocess.run(["open", "-a", app], capture_output=True).returncode
    if rc == 0:
        return f"Opened {app}"

    # 4. Spotlight fallback — catches apps installed outside _APP_DIRS.
    found = _find_app_via_spotlight(app)
    if found:
        rc = subprocess.run(["open", found], capture_output=True).returncode
        if rc == 0:
            return f"Opened {found} (Spotlight match for '{app}')"

    raise RuntimeError(f"Could not open app: {app}")


def handle_search(params: dict[str, Any]) -> str:
    query = _str_param(params, "query", "")
    engine = _str_param(params, "engine", "web").lower()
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
    seconds = _int_param(params, "duration_seconds", 0)
    label = _str_param(params, "label", "Timer") or "Timer"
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
    text = _str_param(params, "text", "")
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
    _dispatch_logger.info(
        "dispatch start intent=%s english=%r params=%s dry_run=%s",
        intent, english, json.dumps(params, ensure_ascii=False), args.dry_run,
    )

    if args.dry_run:
        print(f"DRY RUN — would dispatch {intent} with params={params}", file=sys.stderr)
        _dispatch_logger.info("dispatch end status=dry_run")
        return 0

    handler = HANDLERS.get(intent)
    if handler is None:
        msg = handle_unknown(intent, english)
        print(msg)
        _dispatch_logger.warning("dispatch end status=unknown_intent intent=%s", intent)
        return 2

    try:
        result = handler(params)
    except Exception as exc:
        _notify("LocalAI: action failed", str(exc))
        print(f"Action failed: {exc}", file=sys.stderr)
        _dispatch_logger.exception(
            "dispatch end status=error intent=%s exc=%s", intent, exc
        )
        return 1

    print(result)
    if not args.no_confirm:
        _notify("LocalAI", english or result)
    _dispatch_logger.info("dispatch end status=ok intent=%s result=%r", intent, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
