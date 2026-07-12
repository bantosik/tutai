"""Lock down the register-machine voice grammar (docs/registers.md).

The grammar is a closed, regex-parsed vocabulary — the whole point is
that register commands never reach the gemma classifier. These tests
guard two properties:

  - Every documented phrasing (Polish + English, digits + number words,
    inflected forms of "rejestr") parses to the intended opcode.
  - Ordinary speech does NOT parse — a false positive here would hijack
    a normal utterance away from skills/legacy intents, which is far
    worse than a miss (a miss just falls through to gemma).
"""

from __future__ import annotations

import pytest

from localai.registers import (
    RegisterError,
    RegisterOp,
    parse_asm,
    parse_console_command,
    parse_register_command,
)


def _parse(text: str) -> RegisterOp | None:
    return parse_register_command(text)


# ── positive matrix: (utterance, op, dst, srcs) ──────────────────────────

POSITIVE_CASES = [
    # MOV clipboard → register
    ("Rejestr 2 ze schowka", "MOV", "r2", ["%clip"]),
    ("rejestr 0 z schowka.", "MOV", "r0", ["%clip"]),
    ("Register 3 from clipboard", "MOV", "r3", ["%clip"]),
    ("Skopiuj schowek do rejestru 1", "MOV", "r1", ["%clip"]),
    ("Copy clipboard to register 5", "MOV", "r5", ["%clip"]),
    ("Zapisz schowek do rejestru siedem", "MOV", "r7", ["%clip"]),
    # MOV register → register
    ("Skopiuj rejestr 1 do rejestru 2", "MOV", "r2", ["r1"]),
    ("Copy register one to register two", "MOV", "r2", ["r1"]),
    # MOV %last → register
    ("Zapisz wynik do rejestru 4", "MOV", "r4", ["%last"]),
    ("Save result to register 4", "MOV", "r4", ["%last"]),
    # MOV named → register
    ("Wczytaj tłumacz do rejestru 3", "MOV", "r3", ["@tłumacz"]),
    ("Load fix grammar into register 2", "MOV", "r2", ["@fix-grammar"]),
    # OUT
    ("Wklej rejestr 2", "OUT", None, ["r2"]),
    ("Paste register 6", "OUT", None, ["r6"]),
    ("Skopiuj rejestr 3", "OUT", None, ["r3"]),
    ("Skopiuj rejestr 3 do schowka", "OUT", None, ["r3"]),
    ("Copy register zero", "OUT", None, ["r0"]),
    # CAT
    ("Połącz rejestry 1 i 2", "CAT", None, ["r1", "r2"]),
    ("Połącz rejestry 1, 2 i 3", "CAT", None, ["r1", "r2", "r3"]),
    ("Join registers 4 and 5", "CAT", None, ["r4", "r5"]),
    # SWP
    ("Zamień rejestry 1 i 2", "SWP", None, ["r1", "r2"]),
    ("Zamień rejestr 1 z rejestrem 2", "SWP", None, ["r1", "r2"]),
    ("Swap registers three and four", "SWP", None, ["r3", "r4"]),
    # CLR
    ("Wyczyść rejestr 3", "CLR", "r3", []),
    ("Clear register 7", "CLR", "r7", []),
    ("Wyczyść rejestry", "CLR", None, []),
    ("Clear all registers", "CLR", None, []),
    # SHOW
    ("Pokaż rejestry", "SHOW", None, []),
    ("Show registers", "SHOW", None, []),
    # APL — code by register
    ("Zastosuj rejestr 3 do rejestru 1", "APL", None, ["r3", "r1"]),
    ("Apply register 3 to register 1 and 2", "APL", None, ["r3", "r1", "r2"]),
    ("Zastosuj rejestr 2 do schowka", "APL", None, ["r2", "%clip"]),
    # APL — code by name (named library, falls back to skill bodies)
    ("Zastosuj tłumacz do rejestru 1", "APL", None, ["@tłumacz", "r1"]),
    ("Apply fix grammar to register 0", "APL", None, ["@fix-grammar", "r0"]),
    ("Zastosuj streszczenie do schowka", "APL", None, ["@streszczenie", "%clip"]),
]


@pytest.mark.parametrize("text, op, dst, srcs", POSITIVE_CASES)
def test_positive(text: str, op: str, dst: str | None, srcs: list[str]) -> None:
    parsed = _parse(text)
    assert parsed is not None, f"{text!r} should parse"
    assert parsed.op == op
    assert parsed.dst == dst
    assert parsed.srcs == srcs


def test_sto() -> None:
    parsed = _parse("Zapisz rejestr 2 jako tłumacz formalny")
    assert parsed is not None
    assert parsed.op == "STO"
    assert parsed.srcs == ["r2"]
    assert parsed.name == "tłumacz-formalny"

    parsed = _parse("Save register 1 as email tone")
    assert parsed is not None
    assert parsed.op == "STO"
    assert parsed.name == "email-tone"


def test_apl_in_place() -> None:
    parsed = _parse("Zastosuj rejestr 3 do rejestru 1 w miejscu")
    assert parsed is not None and parsed.op == "APL" and parsed.in_place

    parsed = _parse("Apply fix grammar to register 2 in place")
    assert parsed is not None and parsed.op == "APL" and parsed.in_place
    assert parsed.srcs == ["@fix-grammar", "r2"]

    parsed = _parse("Zastosuj rejestr 3 do rejestru 1")
    assert parsed is not None and not parsed.in_place


def test_out_paste_vs_copy() -> None:
    assert _parse("Wklej rejestr 2").paste is True
    assert _parse("Skopiuj rejestr 2").paste is False


def test_leading_hallucinated_word() -> None:
    # Whisper LM-bias may prepend one short filler word — same tolerance
    # as skill triggers.
    parsed = _parse("To wklej rejestr 2")
    assert parsed is not None and parsed.op == "OUT"


def test_out_of_range_index_raises() -> None:
    # A recognized command with a bad register index must raise (so the
    # pipeline surfaces the error) — NOT return None (which would send
    # the utterance to gemma).
    with pytest.raises(RegisterError):
        _parse("Wyczyść rejestr 9")


# ── negatives: ordinary speech must not parse ────────────────────────────

NEGATIVE_CASES = [
    "",
    "To jest test",
    "Otwórz Slack",
    "Przetłumacz to na angielski",
    "Zanotuj że trzeba kupić mleko",
    # Contains "rejestr" but no opcode shape:
    "Otwórz rejestr zdarzeń",
    "Co to jest rejestr procesora",
    "Rejestracja samochodu kosztuje 180 złotych",
    # Contains "schowek" but no opcode shape:
    "Wyczyść schowek",
    "Co jest w schowku",
    # Opcode verb without register context:
    "Skopiuj ten plik do folderu",
    "Zapisz notatkę o spotkaniu",
    "Zastosuj się do zaleceń",
]


@pytest.mark.parametrize("text", NEGATIVE_CASES)
def test_negative(text: str) -> None:
    assert _parse(text) is None, f"{text!r} must NOT parse as a register op"


# ── assembler syntax (typed console) ─────────────────────────────────────

ASM_CASES = [
    ("MOV r2, %clip", "MOV", "r2", ["%clip"]),
    ("mov r3, r1", "MOV", "r3", ["r1"]),
    ("MOV r0, @tłumacz", "MOV", "r0", ["@tłumacz"]),
    ("SWP r1, r2", "SWP", None, ["r1", "r2"]),
    ("CAT r1, r2, r3", "CAT", None, ["r1", "r2", "r3"]),
    ("APL @kod, r1, r2", "APL", None, ["@kod", "r1", "r2"]),
    ("APL r3, %clip", "APL", None, ["r3", "%clip"]),
    ("OUT r2", "OUT", None, ["r2"]),
    ("CLR r3", "CLR", "r3", []),
    ("CLR *", "CLR", None, []),
    ("SHOW", "SHOW", None, []),
]


@pytest.mark.parametrize("text, op, dst, srcs", ASM_CASES)
def test_asm(text: str, op: str, dst: str | None, srcs: list[str]) -> None:
    parsed = parse_asm(text)
    assert parsed is not None, f"{text!r} should parse as asm"
    assert parsed.op == op
    assert parsed.dst == dst
    assert parsed.srcs == srcs


def test_asm_specials() -> None:
    parsed = parse_asm("APL! r3, r1")
    assert parsed is not None and parsed.op == "APL" and parsed.in_place

    parsed = parse_asm("PASTE r2")
    assert parsed is not None and parsed.op == "OUT" and parsed.paste

    parsed = parse_asm("STO @mój styl, r2")
    assert parsed is not None and parsed.op == "STO" and parsed.name == "mój-styl"

    parsed = parse_asm("SET r2 dowolny tekst, z przecinkiem")
    assert parsed is not None and parsed.op == "SET"
    assert parsed.dst == "r2" and parsed.name == "dowolny tekst, z przecinkiem"

    assert parse_asm("hello world") is None
    assert parse_asm("Przetłumacz to") is None
    with pytest.raises(RegisterError):
        parse_asm("MOV r9, %clip")
    with pytest.raises(RegisterError):
        parse_asm("MOV r2")  # missing src


def test_few_abs_voice_grammar() -> None:
    parsed = _parse("Zbuduj few shot z rejestrów 1 i 2")
    assert parsed is not None and parsed.op == "FEW" and parsed.srcs == ["r1", "r2"]

    parsed = _parse("zbuduj przykłady z rejestrów 1, 2 i 3 4")
    assert parsed is not None and parsed.op == "FEW"
    assert parsed.srcs == ["r1", "r2", "r3", "r4"]

    parsed = _parse("Build examples from registers 0 2")
    assert parsed is not None and parsed.op == "FEW" and parsed.srcs == ["r0", "r2"]

    parsed = _parse("Wyprowadź prompt z rejestrów 1 i 2")
    assert parsed is not None and parsed.op == "ABS" and parsed.srcs == ["r1", "r2"]

    parsed = _parse("Derive prompt from registers 1 2 3 4")
    assert parsed is not None and parsed.op == "ABS"
    assert parsed.srcs == ["r1", "r2", "r3", "r4"]

    # Odd count = recognized command with bad operands → error, not gemma.
    with pytest.raises(RegisterError):
        _parse("Zbuduj few shot z rejestrów 1 2 3")
    with pytest.raises(RegisterError):
        _parse("Wyprowadź prompt z rejestrów 1 2 9")


def test_few_abs_asm() -> None:
    parsed = parse_asm("FEW r1, r2, r3, r4")
    assert parsed is not None and parsed.op == "FEW"
    assert parsed.srcs == ["r1", "r2", "r3", "r4"]

    parsed = parse_asm("ABS r1, r2")
    assert parsed is not None and parsed.op == "ABS" and parsed.srcs == ["r1", "r2"]

    with pytest.raises(RegisterError):
        parse_asm("FEW r1, r2, r3")  # odd
    with pytest.raises(RegisterError):
        parse_asm("ABS r1")  # single operand


def test_console_command_prefers_asm_but_falls_back_to_voice() -> None:
    # Plain asm line.
    parsed = parse_console_command("MOV r2, %clip")
    assert parsed is not None and parsed.op == "MOV"

    # Starts with a mnemonic word (PASTE) but carries voice operands —
    # asm parse errors, voice grammar must win.
    parsed = parse_console_command("paste register 2")
    assert parsed is not None and parsed.op == "OUT" and parsed.paste

    # Voice-only phrasing.
    parsed = parse_console_command("zastosuj tłumacz do schowka")
    assert parsed is not None and parsed.op == "APL"

    # Neither syntax.
    assert parse_console_command("co słychać") is None
