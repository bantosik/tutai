"""Lock down the dictation prefix regex against drift.

Regressions this guards against:
  - Whisper mishears the leading consonant of "dyktuj" as t/d/dz/etc;
    each known class lives in the regex's alternation. Dropping one
    silently regresses dictation triggering on real user audio (this
    happened in 2026-05 when "Tyktuj" was first observed and the regex
    only allowed `d[yiue]kt`).
  - The leading-hallucinated-word slot (`\\w{1,5}\\s+`) lets Whisper's
    LM-bias add a short word before the trigger. Dropping the cap
    would let real command verbs ("Otwórz") swallow into dictation.
"""

from __future__ import annotations

import pytest

from localai.pipeline import _DICTATION_RE


# (input, should_match) — keep exhaustive so removing a known mishear
# class shows up as a failed test rather than as silent dictation loss.
MATCH_CASES = [
    # Canonical Polish forms
    ("dyktuj", True),
    ("Dyktuj", True),
    ("Dyktuje", True),
    ("Dyktować", True),
    ("dyktowanie", True),

    # Mishear classes documented in pipeline.py header comment
    ("Duktuj rest", True),       # D→u vowel mishear
    ("Diktuj coś", True),        # D→i vowel mishear
    ("Dektuj", True),            # D→e vowel mishear
    ("Tyktuj. O, dziękuję.", True),  # D→T consonant mishear (added 2026-05)
    ("Tyktuje rest", True),

    # English forms
    ("dictate this", True),
    ("dictation start", True),
    ("start dictation now", True),

    # Leading hallucinated short word
    ("Pies dyktuj coś", True),
    ("To dyktuj test", True),

    # Negatives — Polish words that look superficially similar
    ("tekst nie powinien", False),   # has 'tekst' but not [dt][yiue]kt
    ("tykać zegar", False),          # 'tyk' but no 'kt'
    ("dziękuję bardzo", False),      # 'dz' not 'd[yiue]kt'
    ("To jest test", False),
    ("powiedz coś", False),
    ("", False),

    # Real command verbs must NOT be swallowed by the leading-hall slot.
    # "Otwórz" is 6 chars, exceeds the 5-char cap, so "Otwórz dyktafon"
    # never reaches the dictation trigger — open_app handles it instead.
    # This is the explicit design choice from pipeline.py's regex comment.
    ("Otwórz dyktafon", False),
    ("uruchom dyktafon", False),  # 'uruchom' is 7 chars, same protection
]


@pytest.mark.parametrize("text, should_match", MATCH_CASES)
def test_dictation_regex(text: str, should_match: bool) -> None:
    m = _DICTATION_RE.match(text)
    assert (m is not None) is should_match, (
        f"regex {'should' if should_match else 'should NOT'} match {text!r}, "
        f"got {m}"
    )


def test_regex_consumes_trigger_prefix_only() -> None:
    """The pattern is prefix-matching: the matched span should cover the
    trigger word and any trailing connectors, leaving the body intact for
    the dispatcher to copy to clipboard."""
    m = _DICTATION_RE.match("Dyktuj coś ważnego.")
    assert m is not None
    body = "Dyktuj coś ważnego."[m.end():]
    assert body == "coś ważnego."

    m = _DICTATION_RE.match("Tyktuj. To jest długie zdanie.")
    assert m is not None
    body = "Tyktuj. To jest długie zdanie."[m.end():]
    assert body == "To jest długie zdanie."
