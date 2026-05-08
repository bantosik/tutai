"""Prompts and schemas for the /intent_fast (small-model + structured-output) path.

Extracted into a separate module so the eval harness can import them and
A/B different prompt variants without restarting the server.

Usage:
    from localai.intent_prompts import (
        ALL_INTENT_LABELS, SIMPLE_INTENTS,
        CLASSIFIER_SYSTEM, PARAMS_SYSTEM_TEMPLATE,
        stage_b_schema,
    )
"""

from __future__ import annotations

from typing import Any


# Full intent vocabulary used for stage-A classification. Must match the
# enum in cli_intent.INTENT_SYSTEM_PROMPT (the 32B prompt).
ALL_INTENT_LABELS: list[str] = [
    "note", "reminder", "calendar", "message", "email",
    "timer", "alarm", "search", "open_app", "weather",
    "system", "speak", "unknown",
]

# Intents the small model can extract reliably given a JSON schema. Anything
# else falls through to the full /intent (32B) — date math, multi-language
# content fields, and recipient disambiguation are where 1.5B class models
# tend to stumble.
SIMPLE_INTENTS: frozenset[str] = frozenset({
    "open_app", "weather", "system", "search", "speak", "unknown",
})


CLASSIFIER_SYSTEM = """\
You classify a voice command into ONE intent label. The user may speak Polish, English, or Spanish. Reply with exactly one label, nothing else.

Labels (with trigger examples):
- open_app: open/launch an application
  PL: "otwórz X", "uruchom X", "włącz X"
  EN: "open X", "launch X", "start X"
- note: create a written note
  PL: "stwórz notatkę", "zapisz notatkę"
  EN: "make a note", "create a note"
- reminder: remind me about something at a future time
  PL: "przypomnij mi", "ustaw przypomnienie"
  EN: "remind me to", "set a reminder"
- calendar: schedule a meeting/event
  PL: "spotkanie", "umów", "dodaj do kalendarza"
  EN: "schedule", "add to calendar", "meeting at"
- message: send a chat/SMS/iMessage
  PL: "napisz do", "wyślij wiadomość"
  EN: "send a message to", "text"
- email: send an email
  PL: "wyślij maila", "wyślij email"
  EN: "send an email", "email"
- timer: countdown timer (relative duration)
  PL: "ustaw timer na X minut"
  EN: "set a timer for X minutes"
- alarm: alarm at a specific clock time
  PL: "obudź mnie o", "ustaw budzik"
  EN: "set an alarm for", "wake me at"
- search: web or Spotlight search
  PL: "szukaj", "wyszukaj"
  EN: "search for", "look up"
- weather: ask about weather
  PL: "jaka pogoda", "prognoza"
  EN: "what's the weather", "forecast"
- system: change volume / brightness / focus / DnD
  PL: "zmień głośność", "tryb skupienia"
  EN: "set volume", "turn on focus"
- speak: read text aloud
  PL: "powiedz", "przeczytaj"
  EN: "say", "read aloud"
- unknown: none of the above fits

DISAMBIGUATION:
- If the command STARTS with an opening verb (otwórz / uruchom / włącz / open / launch / start), the label is ALWAYS `open_app` — the verb overrides any subject noun.
  - "Otwórz notatki" → open_app  (NOT note)
  - "Otwórz kalendarz" → open_app  (NOT calendar)
  - "Open Messages" → open_app  (NOT message)
  - "Uruchom przypomnienia" → open_app  (NOT reminder)"""


PARAMS_SYSTEM_TEMPLATE = """\
Extract parameters for intent "{intent}" from the user's voice command. Output a single JSON object matching the schema.

PRESERVE user-authored content in the ORIGINAL language. Never translate.
- open_app.app_name → literal app name as spoken (see normalization rule below).
- weather.location, search.query → literal place/query as spoken.
- speak.text → ONLY the text the user wants spoken — strip the trigger verb. "Powiedz dzień dobry" → text="dzień dobry"; "Say hello" → text="hello".

APP NAME NORMALIZATION (open_app only, applies ONLY to Polish input):
If the user spoke Polish and the app name is an obvious Whisper mishearing of a Polish system app, output the canonical Polish name. Examples:
  "nożetki"  → "Notatki"
  "dyktofon" → "Dyktafon"
  "kalendaż" → "Kalendarz"
  "pamiętej" → "Przypomnienia"
Canonical PL apps: Notatki, Dyktafon, Kalendarz, Przypomnienia, Wiadomości, Mapy, Pogoda, Zegar, Kontakty, Hasła, Dom, Kalkulator, Ustawienia, Muzyka, Poczta.

DO NOT translate or rename across languages — English commands stay English:
  "Open Voice Memos" → "Voice Memos" (NOT "Dyktafon")
  "Open Messages"    → "Messages"    (NOT "Wiadomości")
  "Open Settings"    → "Settings"    (NOT "Ustawienia")
  "Open Calculator"  → "Calculator"  (NOT "Kalkulator")
  "Otwórz Spotify"   → "Spotify"     (third-party, untouched)

The `english` field is a brief English summary of the whole command."""


def stage_b_schema(intent: str) -> dict[str, Any]:
    """Per-intent JSON schema for stage-B param extraction. Each wraps an
    `english` summary alongside `params` so we get both fields in one
    constrained generation."""
    param_schemas: dict[str, dict[str, Any]] = {
        "open_app": {
            "type": "object",
            "properties": {"app_name": {"type": "string"}},
            "required": ["app_name"],
            "additionalProperties": False,
        },
        "weather": {
            "type": "object",
            "properties": {"location": {"type": ["string", "null"]}},
            "required": ["location"],
            "additionalProperties": False,
        },
        "system": {
            "type": "object",
            "properties": {
                "setting": {"type": "string", "enum": ["volume", "brightness", "focus", "do_not_disturb"]},
                "value": {},
            },
            "required": ["setting", "value"],
            "additionalProperties": False,
        },
        "search": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "engine": {"type": "string", "enum": ["spotlight", "web"]},
            },
            "required": ["query", "engine"],
            "additionalProperties": False,
        },
        "speak": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "unknown": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    return {
        "type": "object",
        "properties": {
            "english": {"type": "string"},
            "params": param_schemas[intent],
        },
        "required": ["english", "params"],
        "additionalProperties": False,
    }
