# LocalAI Registers — Stream Deck plugin

Physical buttons for the prompt-register machine (`docs/registers.md`).
The plugin is a pure HTTP client of the LocalAI server
(`127.0.0.1:8765`): every key press is one `POST /registers/press`
token, and a shared 1 Hz poll of `GET /registers/state` keeps titles
live. The **composer** (command builder) lives in the server, so a
composition started on the deck shows up in the `/registers` web
console and can be finished there — and vice versa.

## Install / update

```bash
cd clients/streamdeck
npm install            # once
npm run pack           # build + package → com.localai.registers.streamDeckPlugin
open com.localai.registers.streamDeckPlugin   # Stream Deck app installs/updates it
```

The LocalAI server must be running (it usually is — LaunchAgent
`com.localai.server`). Keys show `?` when it isn't.

## Actions

**Register token** — one key, one token, picked in the key's settings:

| Group | Tokens | Key shows |
|---|---|---|
| Opcodes | MOV SET APL FEW ABS CAT SWP STO OUT PASTE CLR SHOW | mnemonic (✦ = calls the LLM); lit while it's the active composition |
| Registers | r0–r7 | live content preview; lit while picked into the composition |
| Sources | %clip %last | live preview; lit while picked |
| Controls | GO CANCEL INPLACE | GO shows the composed command while building; INPLACE lit when `!` is on |

**Stored prompt** — an `@name` key. The dropdown lists the named
library plus `kind:llm` skills, fetched live from the server.

**Run skill** — fires one `kind:llm` skill directly (POST `/skills/run`),
no composer involved. The dropdown lists active LLM skills; the optional
"Parametry" text fills the skill's `{transcript}` placeholder. The skill
reads the clipboard exactly like the voice path, so "copy snippet →
press key" replaces speaking the trigger — e.g. an `en-flashcard` key
queues a flashcard in the inbox (`/inbox`) while you keep reading.

## Composing from the deck

Same semantics as clicking in the web console (any-order slot filling),
plus idle smart defaults:

- **register key, nothing open** → `OUT rN` (copy to clipboard)
- **prompt key, nothing open** → starts `APL @name` — press `%clip` or a
  register next; e.g. `@translate` → `%clip` is a two-tap
  "apply prompt to clipboard"
- **%clip / %last, nothing open** → starts `MOV` with it as source —
  press a register to land it
- pressing a lit opcode key cancels; `CANCEL` always clears

`STO` and `SET` need typed text (a name / the literal): start them on
the deck, finish in the web console — the composition is shared.

## Development

```bash
streamdeck link com.localai.registers.sdPlugin   # symlink into the Stream Deck app
npm run watch                                    # rebuild + restart plugin on change
streamdeck validate com.localai.registers.sdPlugin
```

Logs: `com.localai.registers.sdPlugin/logs/` (plugin), plus
`[registers] press …` lines in `/tmp/localai-server.err.log` (server).
