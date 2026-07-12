"""Prompt registers — a tiny voice-operated register machine.

Eight volatile ring registers (`r0`–`r7`) plus a persistent named library
(`@name`) hold plain text. The same register can act as *data* (a copied
paragraph) or as *code* (a prompt template) depending on where it appears
in an opcode — homoiconic, like Lisp. `APL` treats its first operand's
text as an instruction, runs the LLM over the remaining operands, and
writes the result to the lowest free register (or in place).

Opcode set (v0):

    MOV   dst ← src            copy (clipboard / register / named)
    SWP   a ↔ b                exchange two ring registers
    CAT   free ← a, b[, c]     concatenate with blank-line separator
    STO   @name ← src          persist a register into the named library
    CLR   rN | *               empty one register / the whole ring
    APL   free ← code, data…   run code register's text as an LLM prompt
    FEW   free ← in,out,…      pack example pairs into a few-shot prompt
                               (deterministic — no LLM; ends in a {1} slot)
    ABS   free ← in,out,…      induce an instruction from example pairs
                               (LLM; the inverse of APL: data+result → code)
    OUT   src                  emit: paste at cursor or copy to clipboard
    SHOW  —                    notification listing non-empty registers

Voice grammar is deliberately closed and regex-parseable (sub-ms, no LLM):
every command contains the word "rejestr"/"register", so the pipeline can
gate cheaply before trying the opcode patterns. See `parse_register_command`
for the exact phrases (Polish + English).

Named-register resolution on *read* falls back to the skill registry:
`APL @translate` works even though `translate` is a SKILL.md — a saved
prompt and a skill body are the same thing viewed through different
addressing modes.

State persists to `~/.local/share/localai/registers.json` (atomic
write-then-rename) so registers survive menu-app restarts.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

RING_SIZE = 8

# Preview length used by SHOW and the menu-bar HUD.
_PREVIEW_CHARS = 40


class RegisterError(Exception):
    """User-facing register-machine error (bad operand, full ring, …).
    The message is shown in a macOS notification, so keep it short."""


# ─── Register file ────────────────────────────────────────────────────────


def default_registers_path() -> Path:
    return Path("~/.local/share/localai/registers.json").expanduser()


class RegisterFile:
    """Thread-safe register state: 8-slot ring + named library, persisted
    as JSON. `on_change` (if set) fires after every mutation — the menu
    app uses it to refresh the HUD submenu. It may be called from any
    thread; the subscriber is responsible for bouncing to main.

    Two processes share the same file (menu app for voice, server for the
    /registers web console). Writes are atomic (tmp + rename); every
    public accessor first reloads if another process wrote the file since
    our last load/save (mtime+size check — same cheap change detection as
    SkillRegistry). With `watch=True` a daemon thread additionally polls
    every `poll_s` seconds and fires `on_change` on external edits, so
    the menu-bar HUD reflects web-console mutations within ~2s. The
    read-modify-write race between the two processes is theoretical for
    a single user and deliberately not locked across processes."""

    def __init__(
        self, path: Path | None = None, watch: bool = False, poll_s: float = 2.0,
    ) -> None:
        self._path = path if path is not None else default_registers_path()
        self._lock = threading.RLock()
        self._ring: list[str] = [""] * RING_SIZE
        self._named: dict[str, str] = {}
        # (mtime_ns, size) of the file as of our last load/save. None =
        # file absent. Drives the external-change detection in _sync().
        self._disk_state: tuple[int, int] | None = None
        self.on_change: Callable[[], None] | None = None
        self._load()
        if watch:
            self._poll_s = poll_s
            threading.Thread(
                target=self._watch_loop, daemon=True, name="register-watcher"
            ).start()

    # ── persistence ──────────────────────────────────────────────────────

    def _stat_disk(self) -> tuple[int, int] | None:
        try:
            st = self._path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            ring = data.get("ring", [])
            self._ring = [str(x) for x in ring[:RING_SIZE]]
            self._ring += [""] * (RING_SIZE - len(self._ring))
            self._named = {str(k): str(v) for k, v in (data.get("named") or {}).items()}
        except FileNotFoundError:
            pass
        except Exception:
            logger.exception("registers: failed to load %s; starting empty", self._path)
        self._disk_state = self._stat_disk()

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {"version": 1, "ring": self._ring, "named": self._named},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            tmp.replace(self._path)
        except Exception:
            logger.exception("registers: failed to persist %s", self._path)
        self._disk_state = self._stat_disk()

    def _sync(self) -> bool:
        """Reload if another process changed the file since our last
        load/save. Caller must hold the lock. Returns True on reload."""
        if self._stat_disk() != self._disk_state:
            self._load()
            return True
        return False

    def _watch_loop(self) -> None:
        while True:
            try:
                time.sleep(self._poll_s)
                with self._lock:
                    changed = self._sync()
                if changed:
                    self._fire_on_change()
            except Exception:
                logger.exception("register watcher tick failed")

    def _fire_on_change(self) -> None:
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                logger.exception("registers: on_change callback failed")

    def _mutated(self) -> None:
        self._save()
        self._fire_on_change()

    # ── accessors ────────────────────────────────────────────────────────

    @staticmethod
    def _check(idx: int) -> None:
        if not 0 <= idx < RING_SIZE:
            raise RegisterError(f"brak rejestru r{idx} (0–{RING_SIZE - 1})")

    def get_ring(self, idx: int) -> str:
        self._check(idx)
        with self._lock:
            self._sync()
            return self._ring[idx]

    def set_ring(self, idx: int, value: str) -> None:
        self._check(idx)
        with self._lock:
            self._sync()
            self._ring[idx] = value
            self._mutated()

    def get_named(self, name: str) -> str | None:
        with self._lock:
            self._sync()
            return self._named.get(name)

    def set_named(self, name: str, value: str) -> None:
        with self._lock:
            self._sync()
            self._named[name] = value
            self._mutated()

    def delete_named(self, name: str) -> bool:
        """Remove a saved library entry. Returns False when absent (the
        name may still resolve as a skill — those live in SKILL.md files
        and aren't deletable here)."""
        with self._lock:
            self._sync()
            if name not in self._named:
                return False
            del self._named[name]
            self._mutated()
            return True

    def free_index(self) -> int:
        """Lowest empty ring slot. Raises when the ring is full — explicit
        beats silently clobbering something the user staged."""
        with self._lock:
            self._sync()
            for i, v in enumerate(self._ring):
                if not v.strip():
                    return i
        raise RegisterError("wszystkie rejestry zajęte — wyczyść któryś (『wyczyść rejestr N』)")

    def swap(self, a: int, b: int) -> None:
        self._check(a)
        self._check(b)
        with self._lock:
            self._sync()
            self._ring[a], self._ring[b] = self._ring[b], self._ring[a]
            self._mutated()

    def clear(self, idx: int | None = None) -> None:
        with self._lock:
            self._sync()
            if idx is None:
                self._ring = [""] * RING_SIZE
            else:
                self._check(idx)
                self._ring[idx] = ""
            self._mutated()

    def snapshot(self) -> list[str]:
        with self._lock:
            self._sync()
            return list(self._ring)

    def named_names(self) -> list[str]:
        with self._lock:
            self._sync()
            return sorted(self._named)


def preview(text: str, limit: int = _PREVIEW_CHARS) -> str:
    """One-line preview for HUD rows and SHOW notifications."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


# ─── Voice grammar ────────────────────────────────────────────────────────

_NUM_WORDS = {
    "zero": 0, "jeden": 1, "dwa": 2, "trzy": 3, "cztery": 4,
    "pięć": 5, "piec": 5, "sześć": 6, "szesc": 6, "siedem": 7,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7,
}

_NUM_ALT = r"\d+|" + "|".join(_NUM_WORDS)


def _num(tag: str) -> str:
    return rf"(?P<{tag}>{_NUM_ALT})"


def _reg(tag: str) -> str:
    # rejestr / rejestru / rejestrze / rejestrem / rejestry / rejestrów
    return rf"(?:rejestr\w{{0,4}}|register)\s+{_num(tag)}"


# Same leading-hallucination tolerance as skill triggers: Whisper's LM bias
# may prepend one short filler word ("To", "Tak") before the real command.
_LEAD = r"^\s*(?:\w{1,5}\s+)?"
_TAIL = r"[\s.,!?]*$"

_CLIP_WORDS = r"(?:schowek|schowka|schowkiem|clipboard)"
_LAST_WORDS = r"(?:wynik|wyniku|ostatni\s+wynik|result|last\s+result)"
# Library / code names: word chars incl. Polish letters, spaces and dashes.
_NAME = r"[\w\- ]+?"


@dataclass
class RegisterOp:
    """One parsed opcode. `srcs`/`dst` use canonical refs: `r0`–`r7`,
    `@name`, `%clip`, `%last`. `dst=None` means "lowest free register"."""

    op: str                      # MOV SWP CAT STO CLR APL OUT SHOW
    dst: str | None = None
    srcs: list[str] = field(default_factory=list)
    name: str | None = None      # STO target library name
    in_place: bool = False       # APL: overwrite the data register
    paste: bool = False          # OUT: paste at cursor (vs copy only)
    raw: str = ""

    def describe(self) -> str:
        parts = [self.op + ("!" if self.in_place else "")]
        if self.srcs:
            parts.append(", ".join(self.srcs))
        if self.dst:
            parts.append(f"→ {self.dst}")
        if self.name and self.op == "STO":
            parts.append(f"jako @{self.name}")
        return " ".join(parts)


def _norm_name(raw: str) -> str:
    """Spoken names arrive as word sequences ("fix grammar", "Tłumacz") —
    normalize to the kebab-case used by skills and the named library."""
    return re.sub(r"[\s_]+", "-", raw.strip().lower()).strip("-")


def _idx(m: re.Match[str], tag: str) -> int:
    tok = m.group(tag).lower()
    val = int(tok) if tok.isdigit() else _NUM_WORDS[tok]
    if not 0 <= val < RING_SIZE:
        raise RegisterError(f"brak rejestru r{val} (0–{RING_SIZE - 1})")
    return val


# Digit list for pair-based ops (FEW/ABS): "1 i 2", "1, 2 i 3 4", "0 2 4 6".
# Digits only — number words would make the list boundary ambiguous.
_NUM_LIST = r"(?P<nums>\d+(?:[\s,]+(?:(?:i|and|oraz)\s+)?\d+)+)"


def _num_list_refs(nums: str) -> list[str]:
    """Digit list → ring refs, validated as (input, output) pairs."""
    idxs = [int(x) for x in re.findall(r"\d+", nums)]
    for v in idxs:
        if not 0 <= v < RING_SIZE:
            raise RegisterError(f"brak rejestru r{v} (0–{RING_SIZE - 1})")
    if len(idxs) < 2 or len(idxs) % 2:
        raise RegisterError(
            "potrzebuję par wejście/wyjście — parzysta liczba rejestrów (np. 1 2 albo 1 2 3 4)"
        )
    return [f"r{v}" for v in idxs]


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(_LEAD + pattern + _TAIL, re.IGNORECASE)


# Ordered (pattern, builder) table. First hit wins, so more specific
# phrasings (MOV reg→reg) must precede subsumed ones (OUT copy).
_GRAMMAR: list[tuple[re.Pattern[str], Callable[[re.Match[str]], RegisterOp]]] = [
    # SHOW — "pokaż rejestry" / "show registers"
    (
        _rx(r"(?:pokaż|pokaz|wyświetl|wyswietl|show)\s+(?:rejestry|registers)"),
        lambda m: RegisterOp(op="SHOW"),
    ),
    # CLR one — "wyczyść rejestr 3" / "clear register three"
    (
        _rx(rf"(?:wyczyść|wyczysc|wyzeruj|clear)\s+{_reg('a')}"),
        lambda m: RegisterOp(op="CLR", dst=f"r{_idx(m, 'a')}"),
    ),
    # CLR all — "wyczyść rejestry" / "clear all registers"
    (
        _rx(r"(?:wyczyść|wyczysc|wyzeruj|clear)\s+(?:wszystkie\s+|all\s+)?(?:rejestry|registers)"),
        lambda m: RegisterOp(op="CLR", dst=None),
    ),
    # SWP — "zamień rejestry 1 i 2" / "zamień rejestr 1 z rejestrem 2" /
    # "swap registers one and two"
    (
        _rx(
            rf"(?:zamień|zamien|swap)\s+(?:rejestr\w{{0,4}}|registers?)\s+{_num('a')}"
            rf"\s+(?:i|z|ze|and|with)\s+(?:rejestr\w{{0,4}}\s+|registers?\s+)?{_num('b')}"
        ),
        lambda m: RegisterOp(op="SWP", srcs=[f"r{_idx(m, 'a')}", f"r{_idx(m, 'b')}"]),
    ),
    # CAT — "połącz rejestry 1 i 2 [i 3]" / "join registers 1 and 2"
    (
        _rx(
            rf"(?:połącz|polacz|sklej|join|concat\w*)\s+(?:rejestr\w{{0,4}}|registers?)\s+{_num('a')}"
            rf"\s*(?:i|and|,|oraz)\s*{_num('b')}"
            rf"(?:\s*(?:i|and|,|oraz)\s*{_num('c')})?"
        ),
        lambda m: RegisterOp(
            op="CAT",
            srcs=[f"r{_idx(m, 'a')}", f"r{_idx(m, 'b')}"]
            + ([f"r{_idx(m, 'c')}"] if m.group("c") else []),
        ),
    ),
    # STO — "zapisz rejestr 2 jako tłumacz" / "save register 2 as translator"
    (
        _rx(rf"(?:zapisz|save)\s+{_reg('a')}\s+(?:jako|as)\s+(?P<name>{_NAME})"),
        lambda m: RegisterOp(
            op="STO", srcs=[f"r{_idx(m, 'a')}"], name=_norm_name(m.group("name")),
        ),
    ),
    # MOV clipboard→reg — "rejestr 2 ze schowka" / "register 2 from clipboard"
    (
        _rx(rf"{_reg('a')}\s+(?:z|ze|from)\s+{_CLIP_WORDS}"),
        lambda m: RegisterOp(op="MOV", dst=f"r{_idx(m, 'a')}", srcs=["%clip"]),
    ),
    # MOV clipboard→reg — "skopiuj schowek do rejestru 2" / "copy clipboard to register 2"
    (
        _rx(rf"(?:skopiuj|kopiuj|copy|zapisz|save)\s+{_CLIP_WORDS}\s+(?:do|to)\s+{_reg('a')}"),
        lambda m: RegisterOp(op="MOV", dst=f"r{_idx(m, 'a')}", srcs=["%clip"]),
    ),
    # MOV last-result→reg — "zapisz wynik do rejestru 4" / "save result to register 4"
    (
        _rx(rf"(?:skopiuj|kopiuj|copy|zapisz|save)\s+{_LAST_WORDS}\s+(?:do|to)\s+{_reg('a')}"),
        lambda m: RegisterOp(op="MOV", dst=f"r{_idx(m, 'a')}", srcs=["%last"]),
    ),
    # MOV reg→reg — "skopiuj rejestr 1 do rejestru 2" (before OUT copy!)
    (
        _rx(rf"(?:skopiuj|kopiuj|copy)\s+{_reg('a')}\s+(?:do|to)\s+{_reg('b')}"),
        lambda m: RegisterOp(
            op="MOV", dst=f"r{_idx(m, 'b')}", srcs=[f"r{_idx(m, 'a')}"],
        ),
    ),
    # MOV named→reg — "wczytaj tłumacz do rejestru 3" / "load translate into register 3"
    (
        _rx(
            rf"(?:wczytaj|załaduj|zaladuj|load)\s+(?P<name>{_NAME})"
            rf"\s+(?:do|to|into)\s+{_reg('a')}"
        ),
        lambda m: RegisterOp(
            op="MOV", dst=f"r{_idx(m, 'a')}", srcs=["@" + _norm_name(m.group("name"))],
        ),
    ),
    # OUT paste — "wklej rejestr 2" / "paste register 2"
    (
        _rx(rf"(?:wklej|paste)\s+{_reg('a')}"),
        lambda m: RegisterOp(op="OUT", srcs=[f"r{_idx(m, 'a')}"], paste=True),
    ),
    # OUT copy — "skopiuj rejestr 2 [do schowka]" / "copy register 2 [to clipboard]"
    (
        _rx(rf"(?:skopiuj|kopiuj|copy)\s+{_reg('a')}(?:\s+(?:do|to)\s+{_CLIP_WORDS})?"),
        lambda m: RegisterOp(op="OUT", srcs=[f"r{_idx(m, 'a')}"], paste=False),
    ),
    # FEW — "zbuduj few shot z rejestrów 1 i 2 [i 3 i 4]" / "zbuduj przykłady z…"
    # / "build examples from registers 1 2 3 4". Deterministic few-shot
    # packing: consecutive registers are (input, output) pairs.
    (
        _rx(
            r"(?:zbuduj|build)\s+(?:few[\s\-]*shot\w*|przykład\w*|examples?)\s+"
            rf"(?:z|ze|from)\s+(?:rejestr\w{{0,4}}|registers?)\s+{_NUM_LIST}"
        ),
        lambda m: RegisterOp(op="FEW", srcs=_num_list_refs(m.group("nums"))),
    ),
    # ABS — "wyprowadź prompt z rejestrów 1 i 2" / "derive prompt from
    # registers 1 and 2". LLM induces an instruction from the pairs.
    (
        _rx(
            r"(?:wyprowadź|wyprowadz|wywnioskuj|derive|induce)\s+"
            r"(?:prompt|instrukcję|instrukcje|instruction)\s+"
            rf"(?:z|ze|from)\s+(?:rejestr\w{{0,4}}|registers?)\s+{_NUM_LIST}"
        ),
        lambda m: RegisterOp(op="ABS", srcs=_num_list_refs(m.group("nums"))),
    ),
    # APL, code by register — "zastosuj rejestr 3 do rejestru 1 [i 2] [w miejscu]"
    (
        _rx(
            rf"(?:zastosuj|apply)\s+{_reg('c')}\s+(?:do|na|to|on)\s+{_reg('a')}"
            rf"(?:\s+(?:i|and)\s+{_num('b')})?"
            r"(?P<inplace>\s+(?:w\s+miejscu|in\s+place))?"
        ),
        lambda m: RegisterOp(
            op="APL",
            srcs=[f"r{_idx(m, 'c')}", f"r{_idx(m, 'a')}"]
            + ([f"r{_idx(m, 'b')}"] if m.group("b") else []),
            in_place=bool(m.group("inplace")),
        ),
    ),
    # APL, code by register, data = clipboard — "zastosuj rejestr 3 do schowka"
    (
        _rx(rf"(?:zastosuj|apply)\s+{_reg('c')}\s+(?:do|na|to|on)\s+{_CLIP_WORDS}"),
        lambda m: RegisterOp(op="APL", srcs=[f"r{_idx(m, 'c')}", "%clip"]),
    ),
    # APL, code by name — "zastosuj tłumacz do rejestru 1 [i 2] [w miejscu]"
    (
        _rx(
            rf"(?:zastosuj|apply)\s+(?P<name>{_NAME})\s+(?:do|na|to|on)\s+{_reg('a')}"
            rf"(?:\s+(?:i|and)\s+{_num('b')})?"
            r"(?P<inplace>\s+(?:w\s+miejscu|in\s+place))?"
        ),
        lambda m: RegisterOp(
            op="APL",
            srcs=["@" + _norm_name(m.group("name")), f"r{_idx(m, 'a')}"]
            + ([f"r{_idx(m, 'b')}"] if m.group("b") else []),
            in_place=bool(m.group("inplace")),
        ),
    ),
    # APL, code by name, data = clipboard — "zastosuj tłumacz do schowka"
    (
        _rx(rf"(?:zastosuj|apply)\s+(?P<name>{_NAME})\s+(?:do|na|to|on)\s+{_CLIP_WORDS}"),
        lambda m: RegisterOp(op="APL", srcs=["@" + _norm_name(m.group("name")), "%clip"]),
    ),
]


def parse_register_command(text: str) -> RegisterOp | None:
    """Parse an utterance into a RegisterOp, or None when it isn't a
    register command. Cheap gate first: every phrase in the grammar
    contains "rejestr"/"register"/"schowek…rejestr", so anything without
    that substring exits sub-microsecond.

    Raises RegisterError on a *recognized* command with a bad operand
    (register index out of range) — the caller should surface that to the
    user rather than falling through to the gemma classifier.
    """
    lowered = text.lower()
    if not any(w in lowered for w in ("rejestr", "register", "schowk", "clipboard")):
        return None
    for pattern, build in _GRAMMAR:
        m = pattern.match(text)
        if m is None:
            continue
        op = build(m)
        op.raw = text
        return op
    return None


# ─── Assembler syntax (typed console, not voice) ─────────────────────────
#
# The /registers web console accepts terse mnemonics alongside the voice
# grammar:
#
#     MOV r2, %clip        SWP r1, r2         CAT r1, r2[, r3]
#     STO @nazwa, r2       CLR r3 | CLR *     APL[!] kod, dane…
#     FEW in, out[, …]     ABS in, out[, …]   OUT r2 | PASTE r2
#     SHOW                 SET r2 dowolny tekst
#
# SET is console-only (direct literal write — no voice equivalent; you'd
# dictate into the clipboard instead).

_ASM_HEAD_RE = re.compile(r"^\s*([A-Za-z]{3,5})(!?)\s*(.*)$", re.DOTALL)
_ASM_OPS = frozenset(
    {"MOV", "SWP", "CAT", "STO", "CLR", "APL", "FEW", "ABS", "OUT", "PASTE", "SHOW", "SET"}
)
_RING_REF_RE = re.compile(r"^r(\d+)$", re.IGNORECASE)


def _parse_ref_token(tok: str) -> str:
    tok = tok.strip()
    m = _RING_REF_RE.match(tok)
    if m:
        idx = int(m.group(1))
        if not 0 <= idx < RING_SIZE:
            raise RegisterError(f"brak rejestru r{idx} (0–{RING_SIZE - 1})")
        return f"r{idx}"
    if tok.lower() == "%clip":
        return "%clip"
    if tok.lower() == "%last":
        return "%last"
    if tok.startswith("@") and len(tok) > 1:
        return "@" + _norm_name(tok[1:])
    raise RegisterError(f"zły operand: {tok} (r0–r7, @nazwa, %clip, %last)")


def parse_asm(text: str) -> RegisterOp | None:
    """Parse the terse mnemonic syntax. Returns None when the first word
    isn't a known opcode (the caller then tries the voice grammar).
    Raises RegisterError on a known opcode with malformed operands."""
    m = _ASM_HEAD_RE.match(text)
    if m is None:
        return None
    mnemonic, bang, rest = m.group(1).upper(), m.group(2) == "!", m.group(3).strip()
    if mnemonic not in _ASM_OPS:
        return None

    if mnemonic == "SHOW":
        return RegisterOp(op="SHOW", raw=text)
    if mnemonic == "SET":
        # SET rN tekst… (ring) or SET @nazwa tekst… (named library —
        # this is how the web console's inline editor persists edits).
        sm = re.match(r"^(r[0-7]|@\S+)\s+(.+)$", rest, re.IGNORECASE | re.DOTALL)
        if sm is None:
            raise RegisterError("składnia: SET rN tekst… / SET @nazwa tekst…")
        dst_tok = sm.group(1)
        if dst_tok.startswith("@"):
            dst = "@" + _norm_name(dst_tok[1:])
        else:
            dst = dst_tok.lower()
        return RegisterOp(op="SET", dst=dst, name=sm.group(2), raw=text)
    if mnemonic == "CLR":
        if rest in ("", "*"):
            return RegisterOp(op="CLR", dst=None, raw=text)
        return RegisterOp(op="CLR", dst=_parse_ref_token(rest), raw=text)

    parts = [p.strip() for p in rest.split(",") if p.strip()] if rest else []
    if mnemonic == "MOV":
        if len(parts) != 2:
            raise RegisterError("składnia: MOV dst, src")
        return RegisterOp(
            op="MOV", dst=_parse_ref_token(parts[0]),
            srcs=[_parse_ref_token(parts[1])], raw=text,
        )
    if mnemonic == "SWP":
        if len(parts) != 2:
            raise RegisterError("składnia: SWP rA, rB")
        return RegisterOp(op="SWP", srcs=[_parse_ref_token(p) for p in parts], raw=text)
    if mnemonic == "CAT":
        if len(parts) < 2:
            raise RegisterError("składnia: CAT a, b[, c…]")
        return RegisterOp(op="CAT", srcs=[_parse_ref_token(p) for p in parts], raw=text)
    if mnemonic == "STO":
        if len(parts) != 2 or not parts[0].startswith("@"):
            raise RegisterError("składnia: STO @nazwa, src")
        return RegisterOp(
            op="STO", name=_norm_name(parts[0][1:]),
            srcs=[_parse_ref_token(parts[1])], raw=text,
        )
    if mnemonic == "APL":
        if len(parts) < 2:
            raise RegisterError("składnia: APL[!] kod, dane…")
        return RegisterOp(
            op="APL", srcs=[_parse_ref_token(p) for p in parts],
            in_place=bang, raw=text,
        )
    if mnemonic in ("FEW", "ABS"):
        if len(parts) < 2 or len(parts) % 2:
            raise RegisterError(
                f"składnia: {mnemonic} we1, wy1[, we2, wy2…] — pary wejście/wyjście"
            )
        return RegisterOp(
            op=mnemonic, srcs=[_parse_ref_token(p) for p in parts], raw=text,
        )
    # OUT / PASTE
    if len(parts) != 1:
        raise RegisterError(f"składnia: {mnemonic} src")
    return RegisterOp(
        op="OUT", srcs=[_parse_ref_token(parts[0])],
        paste=(mnemonic == "PASTE"), raw=text,
    )


def parse_console_command(text: str) -> RegisterOp | None:
    """Typed-console entrypoint: assembler mnemonics first, voice grammar
    as fallback — one input line, both syntaxes.

    A line can collide: "paste register 2" starts with the PASTE mnemonic
    but carries voice-style operands. When the asm parse errors, the voice
    grammar gets a shot before the asm error surfaces."""
    try:
        op = parse_asm(text)
    except RegisterError:
        voice = parse_register_command(text)
        if voice is not None:
            return voice
        raise
    if op is not None:
        return op
    return parse_register_command(text)


# ─── Execution ────────────────────────────────────────────────────────────


@dataclass
class ExecContext:
    """Side-effect callables injected by the pipeline. Keeps the executor
    testable — tests pass dict-backed fakes, production passes pbpaste/
    pbcopy/insert_text/client.llm."""

    clipboard_read: Callable[[], str]
    clipboard_write: Callable[[str], None]
    paste: Callable[[str], None]
    llm: Callable[[str], str]
    # Resolve a name to a skill body (or None) — the @name fallback that
    # unifies the named library with the SKILL.md registry.
    skill_body: Callable[[str], str | None]
    # Result of the previous opcode (%last). Executor updates it via
    # set_last after LLM ops.
    last: str = ""


# `{1}`..`{9}` positional placeholders in code-register text.
_POSITIONAL_RE = re.compile(r"\{([1-9])\}")


def _echoes_example(result: str, values: list[str]) -> bool:
    """True when the ABS result is a regurgitated example rather than an
    induced instruction. Heuristic: a ≥20-char whitespace-normalized
    window from the start of any example appearing verbatim in the
    result. A real instruction describes the transformation; it has no
    business quoting that much example content."""
    flat_result = " ".join(result.replace("{1}", " ").split())
    for v in values:
        probe = " ".join(v.split())[:60]
        if len(probe) >= 20 and probe in flat_result:
            return True
    return False


def _example_blocks(values: list[str]) -> str:
    """Render (input, output) pairs as labelled blocks — shared by FEW
    (verbatim into the template) and ABS (into the induction prompt)."""
    blocks = [
        f"Wejście:\n{values[i]}\n\nWyjście:\n{values[i + 1]}"
        for i in range(0, len(values), 2)
    ]
    return "\n\n---\n\n".join(blocks)


# ABS meta-prompt — the induction step. Local models are prone to echoing
# an example (with a {1} jammed in) instead of abstracting, so the prompt
# spells out the failure mode and shows one worked induction from a
# DIFFERENT domain (summarization — deliberately unlike translation or
# rewriting, so its instruction can't be copied verbatim into the answer).
# The echo guard in execute() catches models that ignore all of this.
_ABS_META = """Twoim zadaniem jest wyprowadzić INSTRUKCJĘ (prompt wielokrotnego \
użytku), która przekształca wejścia w wyjścia tak, jak pokazują przykłady na końcu.

Zasady:
- Instrukcja opisuje OGÓLNĄ transformację — co zrobić z DOWOLNYM nowym wejściem. \
NIE przepisuj treści przykładów; przykłady to tylko demonstracja transformacji.
- Instrukcja musi zawierać placeholder {1} w miejscu, gdzie zostanie wstawione nowe wejście.
- Napisz ją w języku przykładów.
- Zwróć WYŁĄCZNIE treść instrukcji — bez komentarzy, bez cudzysłowów, bez powtarzania przykładów.

Wzór działania (dla innego zadania):

Wejście:
Spotkanie przełożone z wtorku na czwartek 14:00, sala B zamiast A. Marek prześle agendę do piątku.

Wyjście:
- spotkanie: wt → czw 14:00, sala B
- Marek: agenda do pt

Poprawna instrukcja:
Streść tekst jako krótkie punkty z samymi faktami (kto, co, kiedy). Zwróć tylko punkty:

{1}

Teraz przykłady twojego zadania:

"""


def _render_prompt(code: str, args: list[str]) -> str:
    """Substitute positional `{n}` placeholders; also map the skill-body
    placeholders `{transcript}` / `{clipboard}` / `{input}` to the first
    arg so existing SKILL.md prompts work as code registers unchanged.
    Code with no placeholders gets the args appended, separated by blank
    lines — the zero-ceremony case ("Summarize:" + data)."""
    used = False

    def _sub(m: re.Match[str]) -> str:
        nonlocal used
        i = int(m.group(1)) - 1
        if i < len(args):
            used = True
            return args[i]
        return m.group(0)

    out = _POSITIONAL_RE.sub(_sub, code)
    if args:
        for key in ("transcript", "clipboard", "input"):
            token = "{" + key + "}"
            if token in out:
                out = out.replace(token, args[0])
                used = True
    if not used and args:
        out = out + "\n\n" + "\n\n".join(args)
    return out


def _read_ref(ref: str, regs: RegisterFile, ctx: ExecContext) -> str:
    """Resolve a canonical ref to its text. `@name` checks the named
    library first, then falls back to the skill registry."""
    if ref.startswith("r") and ref[1:].isdigit():
        value = regs.get_ring(int(ref[1:]))
        if not value.strip():
            raise RegisterError(f"rejestr {ref} jest pusty")
        return value
    if ref == "%clip":
        value = ctx.clipboard_read()
        if not value.strip():
            raise RegisterError("schowek jest pusty")
        return value
    if ref == "%last":
        if not ctx.last.strip():
            raise RegisterError("brak ostatniego wyniku")
        return ctx.last
    if ref.startswith("@"):
        name = ref[1:]
        value = regs.get_named(name)
        if value is None:
            value = ctx.skill_body(name)
        if value is None:
            raise RegisterError(f"nie znam „{name}” (ani zapisany, ani skill)")
        return value
    raise RegisterError(f"nieznany operand: {ref}")


def _ring_index(ref: str | None, regs: RegisterFile) -> int:
    """Destination ref → ring index; None allocates the lowest free slot."""
    if ref is None:
        return regs.free_index()
    if ref.startswith("r") and ref[1:].isdigit():
        idx = int(ref[1:])
        regs.get_ring(idx)  # bounds check
        return idx
    raise RegisterError(f"zły rejestr docelowy: {ref}")


def execute(op: RegisterOp, regs: RegisterFile, ctx: ExecContext) -> str:
    """Run one opcode. Returns a short status line for the notification
    and the dispatch log. Raises RegisterError on user errors."""
    if op.op == "SHOW":
        rows = [
            f"r{i}: {preview(v)}" for i, v in enumerate(regs.snapshot()) if v.strip()
        ]
        named = regs.named_names()
        if named:
            rows.append("@: " + ", ".join(named))
        return "\n".join(rows) if rows else "wszystkie rejestry puste"

    if op.op == "SET":
        # Console-only: direct literal write (op.name carries the text).
        # Ring register or named-library entry, by dst prefix.
        text_val = op.name or ""
        if op.dst is not None and op.dst.startswith("@"):
            if not text_val.strip():
                raise RegisterError("pusty tekst — do usunięcia użyj CLR @nazwa")
            regs.set_named(op.dst[1:], text_val)
            return f"@{op.dst[1:]} ← (set) ({len(text_val)} zn.)"
        idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, text_val)
        return f"r{idx} ← (set) ({len(text_val)} zn.)"

    if op.op == "CLR":
        if op.dst is None:
            regs.clear()
            return "wyczyszczono r0–r7"
        if op.dst.startswith("@"):
            if regs.delete_named(op.dst[1:]):
                return f"usunięto @{op.dst[1:]}"
            raise RegisterError(
                f"brak zapisanego @{op.dst[1:]} (skille edytuje się w plikach SKILL.md)"
            )
        idx = _ring_index(op.dst, regs)
        regs.clear(idx)
        return f"wyczyszczono r{idx}"

    if op.op == "SWP":
        a, b = (_ring_index(s, regs) for s in op.srcs)
        regs.swap(a, b)
        return f"r{a} ↔ r{b}"

    if op.op == "MOV":
        value = _read_ref(op.srcs[0], regs, ctx)
        idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, value)
        return f"r{idx} ← {op.srcs[0]} ({len(value)} zn.)"

    if op.op == "CAT":
        parts = [_read_ref(s, regs, ctx) for s in op.srcs]
        value = "\n\n".join(parts)
        idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, value)
        return f"r{idx} ← {' + '.join(op.srcs)} ({len(value)} zn.)"

    if op.op == "STO":
        if not op.name:
            raise RegisterError("brak nazwy dla zapisu")
        value = _read_ref(op.srcs[0], regs, ctx)
        regs.set_named(op.name, value)
        return f"@{op.name} ← {op.srcs[0]}"

    if op.op == "OUT":
        value = _read_ref(op.srcs[0], regs, ctx)
        if op.paste:
            ctx.paste(value)
            return f"wklejono {op.srcs[0]} ({len(value)} zn.)"
        ctx.clipboard_write(value)
        return f"schowek ← {op.srcs[0]} ({len(value)} zn.)"

    if op.op == "FEW":
        # Deterministic few-shot packing: no LLM. The result is a code
        # register — examples verbatim, ending in an open {1} slot.
        values = [_read_ref(r, regs, ctx) for r in op.srcs]
        if len(values) < 2 or len(values) % 2:
            raise RegisterError("FEW wymaga par wejście/wyjście (parzysta liczba operandów)")
        template = (
            _example_blocks(values) + "\n\n---\n\nWejście:\n{1}\n\nWyjście:"
        )
        idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, template)
        return f"r{idx} ← few-shot z {len(values) // 2} par ({len(template)} zn.)"

    if op.op == "ABS":
        # Induction — the inverse of APL: (data, result) pairs → code.
        values = [_read_ref(r, regs, ctx) for r in op.srcs]
        if len(values) < 2 or len(values) % 2:
            raise RegisterError("ABS wymaga par wejście/wyjście (parzysta liczba operandów)")
        result = ctx.llm(_ABS_META + _example_blocks(values)).strip()
        if not result:
            raise RegisterError("LLM zwrócił pustą odpowiedź")
        if _echoes_example(result, values):
            # Model regurgitated an example instead of abstracting — a
            # known local-model failure mode. Refuse rather than write
            # garbage into a register the user then has to decode.
            raise RegisterError(
                "ABS: model powtórzył przykład zamiast wyprowadzić instrukcję — "
                "dodaj drugą parę (np. ABS we1, wy1, we2, wy2) albo napisz prompt ręcznie"
            )
        if "{1}" not in result:
            # Model ignored the placeholder contract — salvage the
            # instruction by appending the slot instead of failing.
            result += "\n\n{1}"
        ctx.last = result
        idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, result)
        return f"r{idx} ← ABS z {len(values) // 2} par — {preview(result)}"

    if op.op == "APL":
        code_ref, *data_refs = op.srcs
        code = _read_ref(code_ref, regs, ctx)
        args = [_read_ref(r, regs, ctx) for r in data_refs]
        prompt = _render_prompt(code, args)
        result = ctx.llm(prompt).strip()
        if not result:
            raise RegisterError("LLM zwrócił pustą odpowiedź")
        ctx.last = result
        if op.in_place:
            # Overwrite the first *ring* data operand; pseudo-sources
            # (%clip) can't be written in place.
            target = next((r for r in data_refs if r.startswith("r")), None)
            if target is None:
                raise RegisterError("w miejscu wymaga rejestru jako danych")
            idx = _ring_index(target, regs)
        else:
            idx = _ring_index(op.dst, regs)
        regs.set_ring(idx, result)
        return f"r{idx} ← {code_ref}({', '.join(data_refs)}) — {preview(result)}"

    raise RegisterError(f"nieznany opcode: {op.op}")
