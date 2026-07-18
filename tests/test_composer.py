"""Composer (global command builder) state machine — press protocol,
any-order slot filling, idle smart defaults, and the round-trip
invariant: every command the composer emits parses via
parse_console_command (and the deterministic ones execute).

Pure Python: the composer takes a `ring_is_empty` callable, so no
RegisterFile is needed except in the round-trip tests.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from localai.composer import OP_ORDER, OPS, Composer, PressResult, spec_dict
from localai.registers import (
    ExecContext,
    RegisterError,
    RegisterFile,
    execute,
    parse_console_command,
)

ALL_FULL = lambda idx: False    # noqa: E731 — every register non-empty
ALL_EMPTY = lambda idx: True    # noqa: E731


@pytest.fixture()
def c() -> Composer:
    return Composer()


def presses(c: Composer, *tokens: str, empty=ALL_FULL) -> PressResult:
    r: PressResult | None = None
    for t in tokens:
        r = c.press(t, empty)
    assert r is not None
    return r


# ── spec sanity ───────────────────────────────────────────────────────────


def test_spec_parity_with_documented_semantics() -> None:
    assert set(OP_ORDER) <= set(OPS)
    assert "PASTE" in OPS and "PASTE" not in OP_ORDER
    # auto ops complete on last fixed pick
    for op in ("MOV", "SWP", "OUT", "CLR"):
        assert OPS[op].auto
    assert OPS["STO"].needs_name and OPS["SET"].needs_text
    assert OPS["SHOW"].immediate and not OPS["SHOW"].slots
    assert OPS["APL"].inplace and OPS["APL"].llm
    for op in ("FEW", "ABS"):
        slot = OPS[op].slots[0]
        assert slot.pair and slot.min_items == 2
    # APL code slot never takes a pseudo-register
    assert "pseudo" not in OPS["APL"].slots[0].accepts
    spec = spec_dict()
    assert spec["order"] == list(OP_ORDER)
    assert spec["ops"]["APL"]["slots"][1]["variadic"]


# ── any-order slot filling ────────────────────────────────────────────────


def test_mov_auto_runs_both_orders(c: Composer) -> None:
    r = presses(c, "MOV", "r2", "%clip")
    assert r.completed and r.command == "MOV r2, %clip"
    r = presses(c, "MOV", "%clip", "r2")
    assert r.completed and r.command == "MOV r2, %clip"


def test_mov_two_registers_first_is_destination(c: Composer) -> None:
    r = presses(c, "MOV", "r1", "r2")
    assert r.command == "MOV r1, r2"


def test_apl_code_slot_rejects_clip_but_data_accepts(c: Composer) -> None:
    c.press("APL", ALL_FULL)
    r = c.press("%clip", ALL_FULL)
    # %clip can't be code → lands in the (variadic) data slot
    assert r.state["slots"][0]["filled"] == []
    assert r.state["slots"][1]["filled"] == ["%clip"]
    c.press("@translate", ALL_FULL)   # lib → fills the open code slot
    r = c.press("GO", ALL_FULL)
    assert r.completed and r.command == "APL @translate, %clip"


def test_empty_register_only_into_allow_empty_slot(c: Composer) -> None:
    def only_r5_empty(idx: int) -> bool:
        return idx == 5

    c.press("MOV", only_r5_empty)
    r = c.press("r5", only_r5_empty)          # empty → dst (allow_empty)
    assert r.state["slots"][0]["filled"] == ["r5"]
    with pytest.raises(RegisterError, match="pusty"):
        # src slot rejects empty registers, dst already taken
        c.press("r5", only_r5_empty)


def test_inplace_toggles_only_on_apl(c: Composer) -> None:
    c.press("APL", ALL_FULL)
    c.press("INPLACE", ALL_FULL)
    c.press("r3", ALL_FULL)
    c.press("r1", ALL_FULL)
    r = c.press("GO", ALL_FULL)
    assert r.command == "APL! r3, r1"
    c.press("MOV", ALL_FULL)
    with pytest.raises(RegisterError):
        c.press("INPLACE", ALL_FULL)


# ── GO gating ─────────────────────────────────────────────────────────────


def test_few_pair_parity_blocks_go(c: Composer) -> None:
    presses(c, "FEW", "r1", "r2", "r3")
    with pytest.raises(RegisterError, match="pary|parzysta"):
        c.press("GO", ALL_FULL)
    c.press("r4", ALL_FULL)
    r = c.press("GO", ALL_FULL)
    assert r.command == "FEW r1, r2, r3, r4"


def test_sto_needs_name(c: Composer) -> None:
    presses(c, "STO", "r2")
    with pytest.raises(RegisterError, match="nazwę"):
        c.press("GO", ALL_FULL)
    c.press("NAME:Mój Styl", ALL_FULL)   # normalizes like spoken names
    r = c.press("GO", ALL_FULL)
    assert r.command == "STO @mój-styl, r2"


def test_set_needs_text(c: Composer) -> None:
    presses(c, "SET", "r0")
    with pytest.raises(RegisterError, match="tekst"):
        c.press("GO", ALL_FULL)
    c.press("TEXT:hello\nworld", ALL_FULL)
    r = c.press("GO", ALL_FULL)
    assert r.command == "SET r0 hello\nworld"


def test_clr_bare_go_means_all(c: Composer) -> None:
    c.press("CLR", ALL_FULL)
    r = c.press("GO", ALL_FULL)
    assert r.command == "CLR *"
    # …and with a pick it auto-runs on that register
    c.press("CLR", ALL_EMPTY)
    r = c.press("r3", ALL_EMPTY)
    assert r.completed and r.command == "CLR r3"


def test_show_is_immediate(c: Composer) -> None:
    r = c.press("SHOW", ALL_FULL)
    assert r.completed and r.command == "SHOW"


# ── lifecycle: toggle, switch, cancel, delete ─────────────────────────────


def test_same_op_toggles_off_and_different_op_replaces(c: Composer) -> None:
    c.press("APL", ALL_FULL)
    r = c.press("APL", ALL_FULL)
    assert not r.state["active"]
    c.press("APL", ALL_FULL)
    r = c.press("CAT", ALL_FULL)
    assert r.state["op"] == "CAT"


def test_cancel_always_ok(c: Composer) -> None:
    r = c.press("CANCEL", ALL_FULL)          # nothing open → still fine
    assert not r.completed and not r.state["active"]
    c.press("MOV", ALL_FULL)
    r = c.press("CANCEL", ALL_FULL)
    assert not r.state["active"]


def test_del_token_removes_operands(c: Composer) -> None:
    presses(c, "CAT", "r1", "r2", "r3")
    r = c.press("DEL:0:1", ALL_FULL)          # drop r2 from the variadic slot
    assert r.state["slots"][0]["filled"] == ["r1", "r3"]
    c.press("MOV", ALL_FULL)
    c.press("r1", ALL_FULL)
    r = c.press("DEL:0", ALL_FULL)            # clear the fixed dst slot
    assert r.state["slots"][0]["filled"] == []


# ── idle smart defaults ───────────────────────────────────────────────────


def test_idle_register_press_copies(c: Composer) -> None:
    r = c.press("r2", ALL_FULL)
    assert r.completed and r.command == "OUT r2"


def test_idle_empty_register_press_errors(c: Composer) -> None:
    with pytest.raises(RegisterError, match="pusty"):
        c.press("r2", ALL_EMPTY)


def test_idle_prompt_press_starts_apl(c: Composer) -> None:
    r = c.press("@translate", ALL_FULL)
    assert not r.completed and r.state["op"] == "APL"
    assert r.state["slots"][0]["filled"] == ["@translate"]
    r = c.press("r1", ALL_FULL)
    r = c.press("GO", ALL_FULL)
    assert r.command == "APL @translate, r1"


def test_idle_pseudo_press_starts_mov(c: Composer) -> None:
    c.press("%clip", ALL_FULL)
    r = c.press("r4", ALL_FULL)               # dst pick → MOV auto-runs
    assert r.completed and r.command == "MOV r4, %clip"


# ── serialization ─────────────────────────────────────────────────────────


def test_to_dict_shape_and_seq_monotonic(c: Composer) -> None:
    d0 = c.to_dict()
    assert d0 == {"active": False, "seq": 0}
    c.press("APL", ALL_FULL)
    c.press("@x", ALL_FULL)
    d = c.to_dict()
    assert d["active"] and d["op"] == "APL"
    assert d["picked"] == ["@x"]
    assert d["pickable"] == {
        "reg": True, "reg_empty": False, "lib": True, "pseudo": True,
    }
    assert not d["can_run"]                   # data slot still short
    assert d["composed"] == "APL @x"
    assert d["seq"] > d0["seq"]


def test_pair_hint_alternates(c: Composer) -> None:
    c.press("FEW", ALL_FULL)
    d = c.to_dict()
    assert "WEJŚCIE" in d["slots"][0]["next_hint"]
    c.press("r1", ALL_FULL)
    assert "WYJŚCIE" in c.to_dict()["slots"][0]["next_hint"]


# ── round-trip invariant ──────────────────────────────────────────────────


def _roundtrip(command: str) -> None:
    op = parse_console_command(command)
    assert op is not None, f"composer emitted unparseable: {command!r}"


def test_all_completed_commands_roundtrip(c: Composer) -> None:
    flows: list[tuple[tuple[str, ...], str]] = [
        (("MOV", "r0", "%last"), "MOV r0, %last"),
        (("SWP", "r1", "r2"), "SWP r1, r2"),
        (("OUT", "@translate"), "OUT @translate"),
        (("PASTE", "r3"), "PASTE r3"),   # parses to op OUT with paste=True
        (("CAT", "r1", "r2", "GO"), "CAT r1, r2"),
        (("CLR", "GO"), "CLR *"),
        (("SHOW",), "SHOW"),
        (("STO", "r2", "NAME:x", "GO"), "STO @x, r2"),
        (("SET", "r0", "TEXT:abc", "GO"), "SET r0 abc"),
        (("ABS", "r1", "r2", "GO"), "ABS r1, r2"),
        (("APL", "INPLACE", "@fix", "r1", "GO"), "APL! @fix, r1"),
    ]
    for tokens, expected in flows:
        r = presses(c, *tokens)
        assert r.completed and r.command == expected
        _roundtrip(r.command)


def test_deterministic_commands_execute(tmp_path: Path, c: Composer) -> None:
    regs = RegisterFile(path=tmp_path / "registers.json")
    regs.set_ring(1, "alpha")
    regs.set_ring(2, "beta")
    copied: list[str] = []
    ctx = ExecContext(
        clipboard_read=lambda: "from-clip",
        clipboard_write=copied.append,
        paste=copied.append,
        llm=lambda p: "LLM",
        skill_body=lambda n: None,
    )
    empty = lambda idx: not regs.snapshot()[idx].strip()  # noqa: E731

    r = presses(c, "CAT", "r1", "r2", "GO", empty=empty)
    execute(parse_console_command(r.command), regs, ctx)
    assert regs.get_ring(0) == "alpha\n\nbeta"

    r = c.press("r1", empty)                   # idle default → OUT r1
    execute(parse_console_command(r.command), regs, ctx)
    assert copied == ["alpha"]

    r = presses(c, "%clip", "r3", empty=empty)  # idle default → MOV r3, %clip
    execute(parse_console_command(r.command), regs, ctx)
    assert regs.get_ring(3) == "from-clip"


# ── concurrency ───────────────────────────────────────────────────────────


def test_go_race_executes_exactly_once(c: Composer) -> None:
    presses(c, "CAT", "r1", "r2")
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def racer() -> None:
        barrier.wait()
        try:
            r = c.press("GO", ALL_FULL)
            with lock:
                outcomes.append(r.command or "?")
        except RegisterError as exc:
            with lock:
                outcomes.append(f"err:{exc}")

    threads = [threading.Thread(target=racer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wins = [o for o in outcomes if o == "CAT r1, r2"]
    errs = [o for o in outcomes if o.startswith("err:")]
    assert len(wins) == 1 and len(errs) == 1
