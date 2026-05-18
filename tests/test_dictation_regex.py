"""Lock down the dictation trigger phrases (and the generic trigger
compiler that backs them) against drift.

Regressions this guards against:
  - Whisper mishears the leading consonant of "dyktuj" as t/d/dz/etc;
    each known class lives in dictation.md as its own trigger phrase
    (`dykt*`, `dukt*`, `dikt*`, `dekt*`, `tykt*`). Dropping one silently
    regresses dictation triggering on real user audio (this happened in
    2026-05 when "Tyktuj" was first observed and the regex only allowed
    `d[yiue]kt`).
  - `_compile_trigger`'s leading-hallucinated-word slot (`\\w{1,5}\\s+`)
    lets Whisper's LM-bias prepend a short word before the trigger.
    Dropping the 5-char cap would let real command verbs ("Otwórz")
    swallow into dictation.

These tests exercise the production code path: load the real
dictation skill from disk, run prefix text through SkillRegistry.match,
and assert the dictation skill wins (or doesn't).
"""

from __future__ import annotations

import pytest

from localai.skills import (
    SkillRegistry,
    builtin_skills_dir,
    user_skills_dir,
)


@pytest.fixture(scope="module")
def registry() -> SkillRegistry:
    """Real built-in registry, no watcher — same parse path as production.
    Scoped to module so we pay the parse cost once across the matrix."""
    return SkillRegistry(
        builtin_dir=builtin_skills_dir(),
        user_dir=user_skills_dir(),
        watch=False,
    )


def _dictation_matches(registry: SkillRegistry, text: str) -> bool:
    m = registry.match(text)
    return m is not None and m.skill.name == "dictation"


# (input, should_match_dictation)
DICTATION_CASES = [
    # Canonical Polish forms — covered by `dykt*` stem
    ("dyktuj", True),
    ("Dyktuj", True),
    ("Dyktuje", True),
    ("Dyktować", True),
    ("dyktowanie", True),

    # Mishear classes — each has its own trigger phrase in dictation.md
    ("Duktuj rest", True),       # D→u vowel mishear (dukt*)
    ("Diktuj coś", True),        # D→i vowel mishear (dikt*)
    ("Dektuj", True),            # D→e vowel mishear (dekt*)
    ("Tyktuj. O, dziękuję.", True),  # D→T consonant mishear (tykt*)
    ("Tyktuje rest", True),

    # English forms
    ("dictate this", True),
    ("dictation start", True),
    ("start dictation now", True),

    # Leading hallucinated short word — generic `(?:\w{1,5}\s+)?` in
    # _compile_trigger, applies to every skill's triggers.
    ("Pies dyktuj coś", True),
    ("To dyktuj test", True),

    # Negatives — Polish words that look superficially similar.
    # `tekst` doesn't match `tekt*` because position 3 is `s`, not `t`.
    ("tekst nie powinien", False),
    ("tykać zegar", False),
    ("dziękuję bardzo", False),
    ("To jest test", False),
    ("powiedz coś", False),
    ("", False),

    # Real command verbs must NOT be swallowed by the leading-hall slot.
    # "Otwórz" is 6 chars, exceeds the 5-char cap, so "Otwórz dyktafon"
    # never reaches the dictation trigger.
    ("Otwórz dyktafon", False),
    ("uruchom dyktafon", False),  # 'uruchom' is 7 chars, same protection
]


@pytest.mark.parametrize("text, should_match", DICTATION_CASES)
def test_dictation_trigger(registry: SkillRegistry, text: str, should_match: bool) -> None:
    got = _dictation_matches(registry, text)
    assert got is should_match, (
        f"dictation {'should' if should_match else 'should NOT'} match {text!r}, "
        f"got match={registry.match(text)}"
    )


def test_trigger_consumes_prefix_only(registry: SkillRegistry) -> None:
    """The compiled pattern is prefix-matching: the matched span should
    cover the trigger word and any trailing connectors, leaving the body
    intact for the dispatcher to copy to clipboard."""
    m = registry.match("Dyktuj coś ważnego.")
    assert m is not None and m.skill.name == "dictation"
    body = "Dyktuj coś ważnego."[len(m.prefix_match):]
    assert body == "coś ważnego."

    m = registry.match("Tyktuj. To jest długie zdanie.")
    assert m is not None and m.skill.name == "dictation"
    body = "Tyktuj. To jest długie zdanie."[len(m.prefix_match):]
    assert body == "To jest długie zdanie."


def test_voice_note_also_matches(registry: SkillRegistry) -> None:
    """voice_note shares the same early-detection path as dictation —
    that's the whole point of generalizing match_trigger. Without this,
    a user pausing during "zanotuj że…" gets cut off by the default
    silence detector."""
    m = registry.match("Zanotuj że trzeba kupić mleko")
    assert m is not None, "voice_note trigger should fire on 'Zanotuj że…'"
    assert m.skill.name == "voice_note"
    # Lenient capture profile must come through — that's the whole reason
    # to detect this early.
    assert m.skill.capture.silence_s >= 4.0
    assert m.skill.capture.max_s >= 60.0
