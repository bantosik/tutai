# Prompt registers

A tiny voice-operated register machine for mixing and matching text and
prompts. Eight visible registers hold plain text; the same register can
act as **data** (a copied paragraph) or as **code** (a prompt template),
depending on where it appears in an opcode — homoiconic, like Lisp.

Implementation: [`registers.py`](../src/localai/registers.py). Pipeline
wiring: Layer 1.5 in [`pipeline.py`](../src/localai/pipeline.py) (regex
shortcut, sub-ms — register commands never reach the gemma classifier).
HUD: "Registers" submenu in the menu bar, one row per register, click to
copy. Web console: `http://127.0.0.1:8765/registers` (menu bar → **Open
Registers**) — see below.

## Register file

| Register | Role | Lifetime |
|---|---|---|
| `r0`–`r7` | working set; results allocate into the **lowest free** slot | `~/.local/share/localai/registers.json`, survives restarts |
| `@name` | named library (saved prompts and snippets) | same JSON; on *read*, misses fall back to `kind: llm` SKILL.md bodies (`@translate` works; saved names shadow skills). The web console lists both — solid chips are saved, dashed chips are skills |
| `%clip` | live system clipboard | read-only |
| `%last` | result of the previous `APL` | transient, not persisted |

When the ring is full, ops that need a free register fail with a
notification instead of silently clobbering a slot.

## Opcodes and voice grammar

Every phrase exists in Polish and English; register indices accept digits
and number words ("rejestr trzy"). One short (≤5 char) hallucinated
leading word is tolerated, same as skill triggers.

| Op | What | Say (PL) | Say (EN) |
|---|---|---|---|
| `MOV` | clipboard → rN | "rejestr 2 ze schowka" / "skopiuj schowek do rejestru 2" | "register 2 from clipboard" / "copy clipboard to register 2" |
| `MOV` | rA → rB | "skopiuj rejestr 1 do rejestru 2" | "copy register 1 to register 2" |
| `MOV` | %last → rN | "zapisz wynik do rejestru 4" | "save result to register 4" |
| `MOV` | @name → rN | "wczytaj tłumacz do rejestru 3" | "load fix grammar into register 3" |
| `OUT` | paste rN at cursor | "wklej rejestr 2" | "paste register 2" |
| `OUT` | copy rN to clipboard | "skopiuj rejestr 2" | "copy register 2" |
| `CAT` | rA+rB[+rC] → free | "połącz rejestry 1 i 2" | "join registers 1 and 2" |
| `SWP` | rA ↔ rB | "zamień rejestry 1 i 2" | "swap registers 1 and 2" |
| `STO` | rN → @name | "zapisz rejestr 2 jako tłumacz formalny" | "save register 2 as email tone" |
| `CLR` | empty rN / all | "wyczyść rejestr 3" / "wyczyść rejestry" | "clear register 3" / "clear all registers" |
| `SHOW` | list non-empty | "pokaż rejestry" | "show registers" |
| `APL` | run code over data → free | "zastosuj rejestr 3 do rejestru 1 [i 2]" / "zastosuj tłumacz do schowka" | "apply register 3 to register 1" / "apply fix grammar to register 0" |
| `APL` | …overwrite data reg | "… w miejscu" | "… in place" |
| `FEW` | pack (in, out) pairs → few-shot prompt (no LLM) | "zbuduj few shot z rejestrów 1 2 [3 4]" | "build examples from registers 1 2" |
| `ABS` | induce instruction from (in, out) pairs (LLM) | "wyprowadź prompt z rejestrów 1 i 2" | "derive prompt from registers 1 2" |

Spoken names normalize to kebab-case ("fix grammar" → `fix-grammar`), so
they line up with skill names and library keys.

## APL semantics (the generative core)

The first operand's text is the prompt; remaining operands are data:

- `{1}`, `{2}`… positional placeholders substitute the data operands.
- `{transcript}` / `{clipboard}` / `{input}` map to the first data
  operand — existing SKILL.md prompt bodies work as code registers
  unchanged.
- No placeholders at all → data is appended after a blank line
  (the zero-ceremony case: `"Streszczenie w 3 punktach:"` + data).

The result goes to the lowest free register (or replaces the data
register with "w miejscu" / "in place") and also becomes `%last`.
`APL` calls the server's `/llm` with the default backend; deterministic
ops never touch an LLM.

## Example sessions

Email pipeline:

    "rejestr jeden ze schowka"                — raw notes → r1
    "zastosuj streszczenie do rejestru 1"     — summary → r2 (lowest free)
    "zastosuj action items do rejestru 1"     — actions → r3
    "połącz rejestry 2 i 3"                   — → r4
    "zastosuj tłumacz formalny do rejestru 4" — → r5
    "wklej rejestr 5"

Save a reusable prompt:

    (copy a prompt draft)
    "rejestr zero ze schowka"
    "zapisz rejestr 0 jako mój styl"
    …later…
    "zastosuj mój styl do schowka"

Iterate on a prompt in place:

    "zastosuj rejestr 3 do rejestru 1"           — try it, result → r0
    (edit r3 via clipboard: "skopiuj rejestr 3", edit, "rejestr 3 ze schowka"… full ring? "wyczyść rejestr 0" first)
    "zastosuj rejestr 3 do rejestru 1 w miejscu" — happy? overwrite r1

## FEW and ABS — deriving prompts from data

`APL` is application: `code + data → result`. These two are the reverse
arrow, `data + result → code` — prompt authoring from material already
in the machine:

- **`FEW in1, out1[, in2, out2…]`** — deterministic few-shot packing.
  Consecutive registers are (input, output) pairs; the result is the
  examples verbatim, labelled `Wejście:`/`Wyjście:`, separated by `---`,
  ending in an open `Wejście: {1}` slot. No LLM call — it's string
  assembly, so nothing is lost or paraphrased. The output is immediately
  `APL`-able and `STO`-able.
- **`ABS in1, out1[, …]`** — induction. The pairs go into a fixed
  meta-prompt asking the LLM for a single standalone instruction
  containing `{1}`; the instruction lands in the lowest free register.
  When the model drops the `{1}` contract, the slot is appended rather
  than failing. Teach-by-demonstration: do a transformation by hand
  once, `ABS`, inspect, `STO`.

The canonical session — turn one manual correction into a reusable tool:

    r1 ← the input you had          (MOV r1, %clip)
    r2 ← the output you hand-wrote  (MOV r2, %clip)
    ABS r1, r2                      → induced prompt in r0
    APL r0, r3                      → test it on a fresh case
    STO @mój-styl, r0               → it's a library entry now

Odd operand counts are rejected at parse time ("potrzebuję par
wejście/wyjście"). Voice forms take digit lists only — number words made
the list boundary ambiguous.

## Web console — `/registers`

Served by the FastAPI server ([`registers_ui.py`](../src/localai/registers_ui.py)
holds the HTML, endpoints in [`server.py`](../src/localai/server.py)).
Register file + named library + `%clip`/`%last` preview on the left, a
console on the right. The console accepts **both syntaxes** on one input
line (typed, with ↑/↓ history):

    MOV r2, %clip        SWP r1, r2         CAT r1, r2[, r3]
    STO @nazwa, r2       CLR r3 | CLR *     APL[!] kod, dane…
    FEW we1, wy1[, …]    ABS we1, wy1[, …]  OUT r2 | PASTE r2
    SHOW                 SET r2 dowolny tekst

plus the full voice grammar ("zastosuj tłumacz do rejestru 1"). `SET` is
console-only (direct literal write); `SET @nazwa tekst…` writes a named
library entry (name is a single token, unlike `STO`'s spoken tail), and
`CLR @nazwa` deletes one — skills can't be deleted here (they're files),
but a saved entry of the same name shadows them and deleting it
un-shadows. `APL` runs through the server's real LLM, and the console
prints the rendered prompt before the result — the whole point is seeing
exactly what prompt your composition produced. `PASTE` degrades to copy
from the web (no cursor to paste at).

### Inline editing

Every register detail (click a row) and library detail (click a chip)
has **Edytuj** — a textarea in place, ⌘⏎ saves, Esc cancels. Saves go
through the console as `SET rN …` / `SET @nazwa …`, so edits are logged
and replayable like any other op. Editing a *skill* chip saves a named
copy that shadows the skill (the SKILL.md file is untouched); **Usuń**
on a saved entry un-shadows it. The state poll skips re-rendering while
an editor is open so it can't eat your cursor.

### Opcode builder

An opcode bar sits above the input line. Clicking an opcode opens a slot
strip; register rows, library chips (`@named` and skills), and the
`%clip`/`%last` chips become pick targets (dashed outline = valid for
the current slot, dimmed = not valid). Every click is a
`/registers/press` token against the **server-side composer** (see
below) — the bar renders server state, and the composed command (shown
live) runs through the same path as typing, so it lands in the log and
history and teaches the syntax. Details:

- Fixed-arity ops (`MOV`, `SWP`, `OUT`, `CLR`) auto-run on the last pick;
  variadic ones (`APL`, `CAT`, `FEW`, `ABS`) enable **Uruchom** once the
  minimum arity (and pair parity) is met.
- `FEW`/`ABS` hint alternates WEJŚCIE/WYJŚCIE per pick, `APL` has a
  "w miejscu" checkbox (composes `APL!`), `STO` takes a name field,
  `SET` opens a textarea — the fluent way to drop external text
  (multiline included) straight into a register.
- Buttons marked ✦ call the LLM. Esc cancels; clicking an operand chip
  removes it and everything after it.

Endpoints:

| Endpoint | What |
|---|---|
| `GET /registers` | the console page |
| `GET /registers/state` | `{ring, named, skills, clip_preview, last_preview, composer, composer_spec}` — UI polls every 2.5s, deck every 1s |
| `POST /registers/exec` | `{command}` → `{ok, op, status, prompt?, duration_ms}` or `{ok: false, error}` |
| `POST /registers/press` | `{token, name?, text?}` — one composer press, see below |

## Composer — the global command builder

The opcode builder's state machine lives in the **server**
([`composer.py`](../src/localai/composer.py)), not in the browser: one
global, in-memory composition (ephemeral, like `%last`) shared by every
client. The web console and the Stream Deck plugin press the same
machine through `POST /registers/press`, so a composition started on
the deck appears in the browser within one poll and can be finished
there — and vice versa.

Press tokens:

| Token | Meaning |
|---|---|
| `MOV` `SET` `APL` `FEW` `ABS` `CAT` `SWP` `STO` `OUT` `PASTE` `CLR` `SHOW` | start a composition; same op again = cancel, different op = replace; `SHOW` completes immediately |
| `r0`–`r7`, `@name`, `%clip`, `%last` | fill the first open slot that accepts the operand (any order — kind decides) |
| `GO` | run if complete, else an error naming what's missing |
| `CANCEL` | drop the composition (always ok) |
| `INPLACE` | toggle the `!` flag (APL only) |
| `NAME:<text>` / `TEXT:<text>` | STO's library name / SET's literal (webapp inputs; also accepted as `name`/`text` request fields alongside `GO`) |
| `DEL:<slot>[:<i>]` | remove a picked operand (webapp chip click) |

Auto ops (`MOV`, `SWP`, `OUT`, `CLR`) complete on the last fixed-slot
pick, without `GO`. An **idle** operand press (no composition open)
gets a smart default:

- `rN` non-empty → `OUT rN` immediately (copy — same as clicking the
  HUD row); empty → error
- `@name` → starts `APL` with it as the code operand
- `%clip` / `%last` → starts `MOV` with it as the source

Response: in-progress presses return `{ok, completed: false,
composer}`; a completing press returns `{ok, completed: true, command,
exec, composer}` where `exec` is the full `/registers/exec`-shaped
result (status, prompt, LLM output). A completed composition always
round-trips through `parse_console_command` — the composer emits plain
console commands and never executes anything itself. The `seq` counter
in the composer dict is monotonic; clients use it to discard stale poll
responses racing a fresher press.

`STO` and `SET` need typed text, which only the webapp has — started on
the deck, they're finished in the browser (the shared composition makes
this a feature, not a bug).

## Clients

- **Web console** — `/registers`, above.
- **Menu-bar HUD** — read-only rows, click to copy (`app.py`).
- **Stream Deck plugin** — [`clients/streamdeck/`](../clients/streamdeck/README.md):
  opcodes, r0–r7, `%clip`/`%last`, stored prompts and GO/CANCEL/INPLACE
  as physical keys. Titles show live register previews (1 s poll); the
  active opcode and picked operands light up; GO's title is the composed
  command. Pure HTTP client of the two endpoints above — register-file
  sync comes for free because everything routes through the server.

### Cross-process state

Menu app (voice) and server (web console) each hold a `RegisterFile` on
the same `registers.json`. Writes are atomic (tmp + rename); every
accessor reloads first when the file's mtime+size changed since the last
load/save. The menu app's instance also runs a 2s watcher (same idiom as
`SkillRegistry`) so the HUD submenu reflects web-console mutations
without a voice command in between. `%last` is intentionally per-process:
"the last result" belongs to the surface that produced it.

## Architecture notes

- **Layer 1.5 shortcut**: the grammar is closed and always contains
  "rejestr"/"register"/"schowek", so `parse_register_command` gates on a
  substring check before trying opcode regexes. Recognized commands with
  a bad operand (register 9) short-circuit with an error notification
  rather than falling through to gemma — the user clearly addressed the
  register machine.
- **Observability**: each op logs to `events.jsonl` as
  `register:<OPCODE>` via the normal dispatch event.
- **HUD**: `RegisterFile.on_change` fires after every mutation; the menu
  app bounces to the main thread and refreshes the submenu titles.
  Clicking a non-empty row copies that register (mouse `OUT`).

## Deliberately not in v0

Planned second wave, in rough value order:

- **`GEN dst, "…"`** — freeform generation from a spoken literal.
- **`MAP` / `RED`** — per-line fan-out and fold over list registers.
- **`VAR` / `JDG`** — n variants into n free registers; judge/merge two
  candidates against criteria held in a register.
- **`REF! rN, "complaint"`** — LLM rewrites the prompt held in rN.
- **Natural-language sugar** — a gemma layer that compiles loose
  phrasings to opcodes when the strict grammar misses.
- **Per-code-register backend** — named library entries carrying a
  `backend:` like skills do.
