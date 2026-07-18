"""Global opcode composer — the server-side command builder.

One composition, shared by every client: the /registers web console and
the Stream Deck plugin drive the same state machine through
`POST /registers/press`, so an APL started with a deck key can be
finished by clicking a register row in the browser (and vice versa).
The state is in-memory and ephemeral, like `%last` — a composition
lives seconds; nothing here touches disk.

This is a Python port of the opcode-builder spec that used to live only
in the web console's JS (registers_ui.py). The tables below are the
single source of truth now; the webapp renders from their serialization
(`spec_dict` / `to_dict`) instead of keeping its own copy.

Press protocol (tokens accepted by `Composer.press`):

    MOV SET APL FEW ABS CAT SWP STO OUT PASTE CLR SHOW
                      start a composition (same op again = cancel,
                      different op = replace; SHOW completes immediately)
    r0…r7  @name  %clip  %last
                      fill the first open slot that accepts the operand
                      (any order — kind decides the slot)
    GO                run if complete, else error naming what's missing
    CANCEL            drop the composition (no-op when none is open)
    INPLACE           toggle the `!` flag (APL only)
    NAME:<text>       set the STO library name   (webapp text inputs)
    TEXT:<text>       set the SET literal text   (webapp text inputs)
    DEL:<slot>[:<i>]  remove a picked operand (webapp chip click)

Idle presses (operand token with no composition open) get smart
defaults, so common flows are one or two deck taps:

    rN (non-empty) →  OUT rN, immediately (copy to clipboard — same as
                      clicking the register's row in the menu-bar HUD)
    @name          →  start APL with @name as the code operand
    %clip / %last  →  start MOV with it as the source

The composer never executes anything: a finished composition is returned
as a plain console command string (`PressResult.command`) which the
caller hands to the same parse/execute path as typed console input.
Invariant: every command this module emits round-trips through
`parse_console_command` — tested in tests/test_composer.py.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from localai.registers import RING_SIZE, RegisterError, _norm_name

# ─── Op / slot spec (1:1 with the former webapp OPS table) ───────────────


@dataclass(frozen=True)
class SlotSpec:
    key: str
    label: str | None
    accepts: frozenset[str]          # subset of {"reg", "lib", "pseudo"}
    variadic: bool = False
    min_items: int = 0
    pair: bool = False               # FEW/ABS parity: operands are (in, out) pairs
    allow_empty: bool = False        # an *empty* ring register may fill this slot
    optional: bool = False           # may stay unfilled at GO (CLR)


@dataclass(frozen=True)
class OpSpec:
    op: str
    desc: str
    llm: bool = False
    auto: bool = False               # complete as soon as all fixed slots fill
    inplace: bool = False            # supports the `!` flag (APL)
    needs_name: bool = False         # STO
    needs_text: bool = False         # SET
    immediate: bool = False          # completes on the opcode press (SHOW)
    allow_run_empty: bool = False    # GO with nothing picked is valid (CLR *)
    slots: tuple[SlotSpec, ...] = ()


def _s(key: str, label: str | None, accepts: str, **kw: Any) -> SlotSpec:
    return SlotSpec(key=key, label=label, accepts=frozenset(accepts.split()), **kw)


OPS: dict[str, OpSpec] = {
    "MOV": OpSpec("MOV", "kopiuj: cel i źródło w dowolnej kolejności", auto=True, slots=(
        _s("cel", "cel (rejestr, może być pusty)", "reg", allow_empty=True),
        _s("źródło", "źródło (rejestr / @nazwa / %clip / %last)", "reg lib pseudo"),
    )),
    "SET": OpSpec("SET", "wpisz/wklej tekst prosto do rejestru", needs_text=True, slots=(
        _s("cel", "cel (rejestr)", "reg", allow_empty=True),
    )),
    "APL": OpSpec("APL", "wykonaj kod na danych (LLM) → wolny rejestr", llm=True, inplace=True, slots=(
        _s("kod", "kod (rejestr / @nazwa)", "reg lib"),
        _s("dane", "dane (rejestr / @ / %clip / %last)", "reg lib pseudo", variadic=True, min_items=1),
    )),
    "FEW": OpSpec("FEW", "pary (wejście, wyjście) → prompt few-shot, bez LLM", slots=(
        _s("pary", None, "reg pseudo", variadic=True, min_items=2, pair=True),
    )),
    "ABS": OpSpec("ABS", "pary (wejście, wyjście) → LLM wyprowadza instrukcję", llm=True, slots=(
        _s("pary", None, "reg pseudo", variadic=True, min_items=2, pair=True),
    )),
    "CAT": OpSpec("CAT", "sklej operandy (pusta linia między) → wolny rejestr", slots=(
        _s("części", "operandy po kolei (min. 2: rejestr / @ / %)", "reg lib pseudo", variadic=True, min_items=2),
    )),
    "SWP": OpSpec("SWP", "zamień zawartość dwóch rejestrów", auto=True, slots=(
        _s("a", "pierwszy rejestr", "reg", allow_empty=True),
        _s("b", "drugi rejestr", "reg", allow_empty=True),
    )),
    "STO": OpSpec("STO", "zapisz do biblioteki @ pod nazwą", needs_name=True, slots=(
        _s("źródło", "źródło (rejestr / @ / %clip / %last)", "reg lib pseudo"),
    )),
    "OUT": OpSpec("OUT", "skopiuj do schowka macOS", auto=True, slots=(
        _s("źródło", "źródło (rejestr / @nazwa / %last)", "reg lib pseudo"),
    )),
    # PASTE is deck-facing sugar (OUT with paste-at-cursor); the webapp
    # opbar doesn't list it (OP_ORDER) because from a browser PASTE
    # degrades to copy anyway.
    "PASTE": OpSpec("PASTE", "wklej pod kursorem", auto=True, slots=(
        _s("źródło", "źródło (rejestr / @nazwa / %last)", "reg lib pseudo"),
    )),
    "CLR": OpSpec("CLR", "wyczyść rejestr (Uruchom bez wyboru = wszystkie)", auto=True, allow_run_empty=True, slots=(
        _s("rejestr", "rejestr — albo Uruchom = wszystkie", "reg", allow_empty=True, optional=True),
    )),
    "SHOW": OpSpec("SHOW", "wypisz niepuste rejestry w konsoli", immediate=True),
}

# Opbar order for the webapp (PASTE deliberately absent — see above).
OP_ORDER = ("MOV", "SET", "APL", "FEW", "ABS", "CAT", "SWP", "STO", "OUT", "CLR", "SHOW")

_RING_TOKEN_RE = re.compile(r"^r(\d+)$", re.IGNORECASE)
_DEL_TOKEN_RE = re.compile(r"^DEL:(\d+)(?::(\d+))?$")


def spec_dict() -> dict[str, Any]:
    """Static op table for clients (webapp opbar labels/flags)."""
    return {
        "order": list(OP_ORDER),
        "ops": {
            name: {
                "desc": spec.desc,
                "llm": spec.llm,
                "auto": spec.auto,
                "inplace": spec.inplace,
                "needs_name": spec.needs_name,
                "needs_text": spec.needs_text,
                "immediate": spec.immediate,
                "allow_run_empty": spec.allow_run_empty,
                "slots": [
                    {
                        "key": s.key,
                        "label": s.label,
                        "accepts": sorted(s.accepts),
                        "variadic": s.variadic,
                        "min_items": s.min_items,
                        "pair": s.pair,
                        "allow_empty": s.allow_empty,
                        "optional": s.optional,
                    }
                    for s in spec.slots
                ],
            }
            for name, spec in OPS.items()
        },
    }


# ─── Composer state machine ──────────────────────────────────────────────


@dataclass
class _Building:
    """One in-progress composition. `filled` mirrors the op's slots:
    a ref-or-None per fixed slot, a list for the (last, at most one)
    variadic slot."""

    op: str
    filled: list[Any]
    name: str = ""
    text: str = ""
    inplace: bool = False


@dataclass
class PressResult:
    completed: bool
    command: str | None
    state: dict[str, Any]
    hint: str | None = None


def _ref_kind(token: str) -> tuple[str, str] | None:
    """Canonicalize an operand token → (ref, kind) or None if it isn't one."""
    m = _RING_TOKEN_RE.match(token)
    if m:
        idx = int(m.group(1))
        if not 0 <= idx < RING_SIZE:
            raise RegisterError(f"brak rejestru r{idx} (0–{RING_SIZE - 1})")
        return f"r{idx}", "reg"
    low = token.lower()
    if low in ("%clip", "%last"):
        return low, "pseudo"
    if token.startswith("@"):
        name = _norm_name(token[1:])
        if not name:
            raise RegisterError("pusta nazwa @")
        return "@" + name, "lib"
    return None


class Composer:
    """Thread-safe global composition state. All mutation goes through
    `press`; a completed composition is cleared *inside the lock* before
    the command string is returned, so two clients racing GO can't both
    execute — the loser sees "brak otwartej kompozycji"."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._b: _Building | None = None
        self._seq = 0

    # ── press ────────────────────────────────────────────────────────────

    def press(
        self, token: str, ring_is_empty: Callable[[int], bool],
    ) -> PressResult:
        token = token.strip()
        if not token:
            raise RegisterError("pusty token")
        with self._lock:
            self._seq += 1
            return self._press_locked(token, ring_is_empty)

    def _press_locked(
        self, token: str, ring_is_empty: Callable[[int], bool],
    ) -> PressResult:
        upper = token.upper()

        if upper == "CANCEL":
            self._b = None
            return self._result(False)

        if upper in OPS:
            spec = OPS[upper]
            if spec.immediate:
                self._b = None
                return self._complete(upper)
            if self._b is not None and self._b.op == upper:
                # Same opcode again = toggle off (deck: press lit key).
                self._b = None
                return self._result(False)
            self._b = _Building(
                op=upper,
                filled=[[] if s.variadic else None for s in spec.slots],
            )
            return self._result(False)

        if upper == "GO":
            if self._b is None:
                raise RegisterError("brak otwartej kompozycji")
            missing = self._missing()
            if missing is not None:
                raise RegisterError(f"jeszcze nie mogę uruchomić: {missing}")
            return self._finish()

        if upper == "INPLACE":
            if self._b is None:
                raise RegisterError("brak otwartej kompozycji")
            if not OPS[self._b.op].inplace:
                raise RegisterError(f"{self._b.op} nie obsługuje „w miejscu”")
            self._b.inplace = not self._b.inplace
            return self._result(False)

        if token.startswith("NAME:"):
            if self._b is None or not OPS[self._b.op].needs_name:
                raise RegisterError("NAME: pasuje tylko do otwartego STO")
            self._b.name = _norm_name(token[5:])
            return self._result(False)

        if token.startswith("TEXT:"):
            if self._b is None or not OPS[self._b.op].needs_text:
                raise RegisterError("TEXT: pasuje tylko do otwartego SET")
            self._b.text = token[5:]
            return self._result(False)

        dm = _DEL_TOKEN_RE.match(token)
        if dm:
            return self._delete(int(dm.group(1)), dm.group(2))

        ref_kind = _ref_kind(token)
        if ref_kind is None:
            raise RegisterError(
                f"nieznany token: {token} (opcode, r0–r7, @nazwa, %clip, %last, "
                "GO, CANCEL, INPLACE)"
            )
        ref, kind = ref_kind

        if self._b is None:
            return self._idle_default(ref, kind, ring_is_empty)
        return self._pick(ref, kind, ring_is_empty)

    # ── idle smart defaults ──────────────────────────────────────────────

    def _idle_default(
        self, ref: str, kind: str, ring_is_empty: Callable[[int], bool],
    ) -> PressResult:
        if kind == "reg":
            if ring_is_empty(int(ref[1:])):
                raise RegisterError(f"rejestr {ref} jest pusty")
            return self._complete(f"OUT {ref}", hint=f"schowek ← {ref}")
        if kind == "lib":
            self._b = _Building(op="APL", filled=[ref, []])
            return self._result(False, hint=f"APL {ref} — wybierz dane")
        # pseudo → MOV source pre-filled; next register press completes.
        self._b = _Building(op="MOV", filled=[None, ref])
        return self._result(False, hint=f"MOV ← {ref} — wybierz rejestr docelowy")

    # ── slot filling ─────────────────────────────────────────────────────

    def _slot_index_for(
        self, kind: str, is_empty_reg: bool,
    ) -> int:
        assert self._b is not None
        slots = OPS[self._b.op].slots
        for s, slot in enumerate(slots):
            if not slot.variadic and self._b.filled[s] is not None:
                continue
            if kind not in slot.accepts:
                continue
            if kind == "reg" and is_empty_reg and not slot.allow_empty:
                continue
            return s
        return -1

    def _pick(
        self, ref: str, kind: str, ring_is_empty: Callable[[int], bool],
    ) -> PressResult:
        assert self._b is not None
        is_empty = kind == "reg" and ring_is_empty(int(ref[1:]))
        s = self._slot_index_for(kind, is_empty)
        if s == -1:
            if is_empty:
                raise RegisterError(
                    f"{ref} jest pusty — tu potrzebny rejestr z zawartością"
                )
            raise RegisterError(f"{self._b.op}: brak wolnego miejsca na {ref}")
        spec = OPS[self._b.op]
        slot = spec.slots[s]
        if slot.variadic:
            self._b.filled[s].append(ref)
        else:
            self._b.filled[s] = ref
        if (
            spec.auto
            and not spec.needs_name
            and not spec.needs_text
            and self._all_fixed_filled()
        ):
            return self._finish()
        return self._result(False)

    def _delete(self, s: int, item: str | None) -> PressResult:
        if self._b is None:
            raise RegisterError("brak otwartej kompozycji")
        slots = OPS[self._b.op].slots
        if not 0 <= s < len(slots):
            raise RegisterError(f"zły slot: {s}")
        if slots[s].variadic:
            items = self._b.filled[s]
            i = int(item) if item is not None else len(items) - 1
            if not 0 <= i < len(items):
                raise RegisterError(f"zły operand: {s}:{item}")
            items.pop(i)
        else:
            self._b.filled[s] = None
        return self._result(False)

    # ── completion ───────────────────────────────────────────────────────

    def _all_fixed_filled(self) -> bool:
        assert self._b is not None
        for s, slot in enumerate(OPS[self._b.op].slots):
            if not slot.variadic and not slot.optional and self._b.filled[s] is None:
                return False
        return True

    def _missing(self) -> str | None:
        """First unmet GO requirement, phrased for a notification."""
        assert self._b is not None
        spec = OPS[self._b.op]
        if spec.needs_name and not self._b.name:
            return "podaj nazwę @ (pole nazwy w konsoli)"
        if spec.needs_text and not self._b.text.strip():
            return "podaj tekst (pole tekstu w konsoli)"
        for s, slot in enumerate(spec.slots):
            v = self._b.filled[s]
            if slot.variadic:
                if len(v) < slot.min_items:
                    return f"za mało operandów w „{slot.key}” (min. {slot.min_items})"
                if slot.pair and len(v) % 2:
                    return "pary wejście/wyjście — parzysta liczba operandów"
            elif v is None and not slot.optional:
                return f"brak operandu „{slot.key}”"
        return None

    def _can_run(self) -> bool:
        return self._b is not None and self._missing() is None

    def _composed(self) -> str:
        assert self._b is not None
        b, spec = self._b, OPS[self._b.op]
        if b.op == "STO":
            return f"STO @{b.name or '…'}, {b.filled[0] or '…'}"
        if b.op == "SET":
            return f"SET {b.filled[0] or '…'} {b.text or '…'}"
        if b.op == "CLR":
            return f"CLR {b.filled[0]}" if b.filled[0] is not None else "CLR *"
        toks: list[str] = []
        for s, slot in enumerate(spec.slots):
            v = b.filled[s]
            if slot.variadic:
                toks.extend(v)
            elif v is not None:
                toks.append(v)
            elif not slot.optional:
                toks.append("…")
        head = b.op + ("!" if b.inplace else "")
        return head + (" " + ", ".join(toks) if toks else "")

    def _finish(self) -> PressResult:
        command = self._composed()
        self._b = None
        return self._complete(command)

    def _complete(self, command: str, hint: str | None = None) -> PressResult:
        return PressResult(
            completed=True, command=command, state=self._to_dict_locked(),
            hint=hint,
        )

    def _result(self, completed: bool, hint: str | None = None) -> PressResult:
        return PressResult(
            completed=completed, command=None, state=self._to_dict_locked(),
            hint=hint,
        )

    # ── serialization ────────────────────────────────────────────────────

    def cancel(self) -> None:
        with self._lock:
            self._seq += 1
            self._b = None

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return self._to_dict_locked()

    def _to_dict_locked(self) -> dict[str, Any]:
        if self._b is None:
            return {"active": False, "seq": self._seq}
        b, spec = self._b, OPS[self._b.op]
        slots = []
        for s, slot in enumerate(spec.slots):
            v = b.filled[s]
            filled = list(v) if slot.variadic else ([v] if v is not None else [])
            d: dict[str, Any] = {
                "key": slot.key,
                "label": slot.label,
                "filled": filled,
                "variadic": slot.variadic,
                "pair": slot.pair,
                "optional": slot.optional,
            }
            if slot.variadic and slot.pair:
                d["next_hint"] = (
                    f"+ kliknij {'WEJŚCIE' if len(filled) % 2 == 0 else 'WYJŚCIE'} "
                    f"pary {len(filled) // 2 + 1}"
                )
            elif slot.variadic:
                d["next_hint"] = f"+ {slot.label}"
            slots.append(d)
        picked = {r for s in slots for r in s["filled"]}
        return {
            "active": True,
            "seq": self._seq,
            "op": b.op,
            "inplace": b.inplace,
            "name": b.name,
            "text_len": len(b.text),
            "slots": slots,
            "picked": sorted(picked),
            "pickable": {
                "reg": self._slot_index_for("reg", False) != -1,
                "reg_empty": self._slot_index_for("reg", True) != -1,
                "lib": self._slot_index_for("lib", False) != -1,
                "pseudo": self._slot_index_for("pseudo", False) != -1,
            },
            "can_run": self._can_run(),
            "composed": self._composed(),
        }
