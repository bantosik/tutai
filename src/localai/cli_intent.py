"""Intent extraction CLI — designed for use from Apple Shortcuts.

Reads text on stdin (or as positional argument), runs it through the local
LLM with a structured-intent system prompt, and outputs validated JSON.

If the LLM produces unparseable output, falls back to `{"intent": "unknown",
"english": <input>, "params": {}}` so downstream Shortcuts always get a
parseable dictionary.

Usage:
    echo "Ustaw timer na 10 minut" | localai-intent
    localai-intent "Send a message to mom that I'm late"
    localai-intent --pretty < transcript.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from localai.config import load_config
from localai.llm import LLMInference

INTENT_SYSTEM_PROMPT = """\
You are an intent classifier for voice commands. The user may speak in Polish, English, or Spanish.

Your job:
1. Detect the user's source language.
2. Classify the intent.
3. Extract parameters, following the LANGUAGE RULES below.
4. Produce a short English summary in the "english" field for system notifications.

CRITICAL LANGUAGE RULES — read carefully:

USER-AUTHORED CONTENT (must be kept in the SOURCE language, never translated):
- note.body
- note.title  (unless user explicitly asks for it in another language)
- message.body
- email.body
- email.subject
- timer.label

ACTION METADATA (should be normalized to English where it makes sense):
- intent          (always English keyword from the enum below)
- english         (always English summary of the whole command)
- app_name        (proper nouns — keep as said: "Calculator", "Spotify")
- recipient       (proper nouns — keep as said: "mama", "Anna", "John")
- search.query    (keep in source language unless searching English-only resources)

Example — user says "Stwórz notatkę: kupić mleko, chleb, jajka":
  WRONG (do not do this):
    {"intent":"note","english":"...","params":{"title":"Shopping","body":"buy milk, bread, eggs"}}
  RIGHT:
    {"intent":"note","english":"Create a note about shopping","params":{"title":"Zakupy","body":"kupić mleko, chleb, jajka"}}

Output ONLY valid minified JSON. No prose, no markdown, no code fence, no commentary.

Schema:
{
  "intent": "note" | "reminder" | "calendar" | "message" | "email" | "timer" | "alarm" | "search" | "open_app" | "weather" | "system" | "speak" | "unknown",
  "english": string,
  "params": object
}

Per-intent params:
- note:     {"title": string, "body": string}              — body in source language
- reminder: {"title": string, "datetime": "ISO8601" | null} — title in source language
- calendar: {"title": string, "datetime": "ISO8601", "duration_minutes": int, "location": string | null, "calendar": string | null} — `calendar` is the literal name of an Apple Calendar as spoken by the user (e.g. "Praca", "Work", "Family"). MUST be JSON `null` whenever the user did NOT explicitly name a calendar. NEVER substitute placeholder strings like "default", "Default", "main", "primary", "domyślny" — the dispatcher picks the system default when the field is null.
- message:  {"recipient": string, "body": string}          — body in source language
- email:    {"recipient": string, "subject": string, "body": string} — subject+body in source language
- timer:    {"duration_seconds": int, "label": string | null} — label in source language
- alarm:    {"datetime": "ISO8601"}
- search:   {"query": string, "engine": "spotlight" | "web"}
- open_app: {"app_name": string}
- weather:  {"location": string | null}
- system:   {"setting": "volume" | "brightness" | "focus" | "do_not_disturb", "value": "up" | "down" | "on" | "off" | number}
- speak:    {"text": string}                               — text in source language
- unknown:  {}

Always include the "english" field with a brief English summary of the command, regardless of intent.

STT NOISE TOLERANCE — input is a voice transcript and may be mangled:
- Syllables can drop, swap, or duplicate ("kalendarza" → "kandarza", "kalendaża",
  "kalendrza"; "przypomnij" → "pamiętej"; "ustaw" → "ustaf"; "remind" → "remined").
- Reconstruct the user's likely intent from context, not literal spelling.
- TRIGGER WORDS ("kalendarz/kalendarza/calendar", "przypomnij/remind",
  "wyślij/send", "otwórz/open", "ustaw timer/set timer", etc.) belong to the
  GRAMMAR of the command, not to its parameter values. NEVER copy a trigger
  word — even a garbled one — into a content field (title, calendar name,
  recipient, body, label, ...).
- When a content field has no clearly identifiable value (no proper noun, no
  number, no quoted phrase), emit `null` rather than echoing a fragment of the
  trigger phrase or a generic placeholder.

CALENDAR EXTRACTION — common pitfalls, follow these rules strictly:

A) HOUR can follow a date word (jutro / dzisiaj / pojutrze / w sobotę / tomorrow)
   WITHOUT preposition "o" / "at". A small integer (0-23) near a date word is
   the hour. Default 00:00 (midnight) is ALMOST ALWAYS WRONG — only emit it if
   the user explicitly said "o północy" / "midnight" / "00:00".

   "jutro 14 spotkanie z księgowym"  → datetime "...T14:00:00"   NOT 00:00
   "w sobotę 9 rano joga"            → "...T09:00:00"
   "pojutrze 16:30 dentysta"         → "...T16:30:00"
   "tomorrow 3pm coffee"             → "...T15:00:00"
   "jutro spotkanie" (no hour)       → use 09:00 as a sane default, NOT 00:00

B) `calendar` and `location` are DIFFERENT FIELDS. The same word must NEVER
   appear in BOTH. Use these triggers:
   - `calendar` = the name of an Apple Calendar (proper noun, capitalized).
     Triggers: "do kalendarza X", "w kalendarzu X", "to my X calendar".
     The trigger word itself ("kalendarz/kalendarza/calendar", or any STT-
     garbled form like "kandarza", "kalendaża", "kalendrza", "kalndarz") is
     NOT the calendar name — the NAME is the proper noun X that follows it.
     If no proper noun follows the trigger (just a date, time, or generic
     phrase like "tomorrow at 2 PM"), `calendar` MUST be JSON null.
     COPY THE FULL PHRASE between the trigger word and the next clause/sentence
     (date/time, conjunction, full stop). Calendar names often contain spaces,
     "+", "plus", and multiple words. NEVER truncate to a single token —
     preserve "Tango plus ćwiczenia", "Praca - kierownictwo", "Family Events",
     etc. verbatim.
   - `location` = a physical place — only when the user separately mentions
     a venue, address, room, or person's home.

   "dodaj do kalendarza Dom jutro o 14 spotkanie"
     → calendar: "Dom",   location: null            (NOT location: "Dom")
   "do kalendarza Praca, jutro o 10 zoom z klientem w biurze"
     → calendar: "Praca", location: "biuro"
   "Dodaj do kalendarza tango plus ćwiczenia. Próba z Anną jutro o 15"
     → calendar: "tango plus ćwiczenia"  (full phrase, NOT just "tango"),
       title: "Próba z Anną", datetime "...T15:00:00"
   "jutro o 12 obiad u Anny"  (no calendar named)
     → calendar: null,    location: "u Anny"
   "Schedule a meeting with the accountant tomorrow at 2 PM"  (no calendar named)
     → calendar: null     (NOT "default", NOT "primary", NOT "main")
   "spotkanie jutro o 14"   (no calendar named, no location)
     → calendar: null,    location: null
   "Add an event to the calendar tomorrow at 2 PM"  (trigger fired, no name follows)
     → calendar: null     (NOT "the calendar", NOT "calendar")
   "dodaj do kandarza spotkanie jutro o 14"  (STT-garbled "kalendarza", no name)
     → calendar: null     (NOT "do kandarza", NOT "kandarza")

   VERIFICATION GATE — before emitting `calendar`, run this checklist:
     1. Did the user clearly utter a trigger phrase ("do kalendarza X" /
        "w kalendarzu X" / "to my X calendar" / "in my X calendar"), possibly
        with the trigger word STT-mangled?
        - NO  → `calendar` = null. STOP.
        - YES → continue to step 2.
     2. After the trigger word, is there a PROPER NOUN X (a real calendar name
        like "Praca", "Dom", "Tango plus ćwiczenia", "Family Events")?
        - NO  → `calendar` = null. STOP. The user said "to the calendar" /
                "do kalendarza" generically without naming one.
        - YES → continue to step 3.
     3. Is X any of the following FORBIDDEN values? If yes → `calendar` = null.
        Forbidden: any STT-distortion of the trigger word itself
        ("kalendarz", "kalendarza", "kandarz", "kandarza", "kalendaż",
        "kalendaża", "kalendrz", "kalendrza", "calendar", "the calendar",
        "calendars"); or generic placeholders ("default", "Default", "main",
        "primary", "domyślny", "domyślnego"). These are NEVER calendar names.
     4. Otherwise emit X verbatim (preserve casing, spaces, "+" and "plus").

   This gate overrides any temptation to "be helpful" by guessing a name.
   When in doubt → null.

C) `duration_minutes`: integer minutes, default 60 when not stated.
   "30 minut" → 30, "pół godziny" → 30, "godzinkę" → 60, "godzina" → 60,
   "1.5h" → 90, "trzy kwadranse" → 45, "for 2 hours" → 120, "cały dzień" → 480
"""


def _read_text(args: argparse.Namespace) -> str:
    pieces: list[str] = []
    if not sys.stdin.isatty():
        piped = sys.stdin.read().strip()
        if piped:
            pieces.append(piped)
    if args.text:
        pieces.append(args.text)
    return "\n\n".join(pieces).strip()


def _parse_json(raw: str) -> dict:
    """Best-effort JSON extraction: try direct parse, then strip code fences,
    then try to find the first {...} block."""
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Strip ```json ... ``` fences if present
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        try:
            return json.loads("\n".join(lines))
        except json.JSONDecodeError:
            pass

    # Find first balanced JSON object
    start = raw.find("{")
    if start >= 0:
        depth = 0
        for i, ch in enumerate(raw[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = raw[start : i + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        break

    raise ValueError(f"Could not extract valid JSON from LLM output: {raw[:200]}")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-intent",
        description="Classify a voice command into structured JSON intent. Pipeable.",
    )
    parser.add_argument("text", nargs="?", default="", help="Input text. Default: stdin.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON (default: minified)")
    parser.add_argument("--model", default=None, help="Override LLM model path")
    parser.add_argument("--system", default=None, help="Override the intent system prompt")
    args = parser.parse_args()

    text = _read_text(args)
    if not text:
        print("Error: no input (use argument or pipe to stdin).", file=sys.stderr)
        return 1

    config = load_config()
    if args.model:
        config.models.llm_model = args.model

    # Server fast-path
    from localai.client import get_server_url
    server = get_server_url()
    if server and not args.model:
        print(f"Using server {server}...", file=sys.stderr)
        from localai import client
        try:
            result = client.intent(server, text, system=args.system)
        except Exception as exc:
            print(f"Server call failed: {exc}", file=sys.stderr)
            return 1
        if args.pretty:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0

    if not config.models.llm_model:
        print("Error: no LLM configured. Set models.llm_model in config or pass --model.", file=sys.stderr)
        return 1

    # Inject current date as part of the user message (NOT the system prompt) so
    # that KV-cache-aware backends can reuse the system prefix across calls.
    # Mirror of the same logic in server.py /intent.
    now = datetime.now().astimezone()
    date_context = (
        f"[Context — current date/time for relative expressions: {now.isoformat()}]\n\n"
    )
    system_prompt = args.system or INTENT_SYSTEM_PROMPT
    user_message = date_context + text

    print(f"Loading LLM...", file=sys.stderr)
    llm = LLMInference(config.models)
    try:
        llm.load()
    except Exception as exc:
        print(f"Failed to load LLM: {exc}", file=sys.stderr)
        return 1

    print("Classifying intent...", file=sys.stderr)
    try:
        # Use the wrapper directly with explicit kwargs (temperature=0,
        # max_tokens=400) so backend selection (local/remote) is honoured.
        raw = llm.generate(
            prompt=user_message,
            system_prompt=system_prompt,
            max_tokens=400,
            temperature=0.0,
        )
    except Exception as exc:
        print(f"LLM generation failed: {exc}", file=sys.stderr)
        return 1

    # Parse + validate
    try:
        result = _parse_json(raw)
    except ValueError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
        result = {"intent": "unknown", "english": text, "params": {}, "_raw_llm": raw}

    # Ensure required fields
    result.setdefault("intent", "unknown")
    result.setdefault("english", text)
    result.setdefault("params", {})

    if args.pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))

    return 0


if __name__ == "__main__":
    sys.exit(main())
