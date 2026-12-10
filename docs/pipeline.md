# Voice command pipeline

How a single utterance flows from microphone to dispatched action.
Reflects the architecture as of the gemma-classifier migration (May 2026).

## TL;DR

```
mic → wake-word → capture → STT → classify (3 layers) → dispatch
                     │                  │
                     │                  ├─ open_app regex      (sub-ms)
                     ├─ mid-flight      ├─ gemma `choice`      (~500ms warm)
                     │  dictation       └─ legacy /intent_fast (~1-15s)
                     │  regex
                     │
                     └─ default profile silence=1.2s max=30s
```

Two micro-optimization regex shortcuts (`open_app`, `dictation`),
everything else goes through gemma `choice` over loaded skill names.
Mid-flight dictation switches capture profile to lenient
(silence=4s, max=180s) before silence detection kicks in.

## Anatomy of an utterance

```
t=0.00  wake-word fires (openWakeWord score >= threshold)
        │
        │  WakeListener._enter_armed
        │
        ▼
t=0.00  S_ARMED — beep, start audio capture
        │
        ├─ default profile: silence_s=1.2s, max_s=30s
        ├─ leading chunk (80ms) seeded
        └─ Silero VAD + RMS fallback runs per chunk

t=0.00..1.50    audio accumulates, _heard_voice tracked
                │
                └─ at samples >= 1.5s AND _heard_voice:
                   → spawn _run_trigger_detection worker thread

t=1.50..1.70    [worker] prefix STT on first 1.5s
                │
                ├─ Pipeline.prefix_stt → mlx-whisper
                └─ ~200ms warm

t=1.70          [worker] Pipeline.match_trigger(prefix_text)
                │
                └─ HARDCODED REGEX: _DICTATION_RE
                   matches d[yiu]kt* / dictat* / "start dictation"
                   ─────────────────────────────────────────────
                   HIT  → with lock, if state==ARMED:
                         self._current_profile = lenient (4s/180s)
                         self._matched = TriggerMatch(...)
                         (audio thread reads new profile next tick)
                   MISS → datalog.trigger_miss(uid, prefix_text, ...)
                         (default profile stays — silence=1.2s/max=30s)

t=...           audio capture continues with current profile
                │
                ├─ silence detector reads self._current_profile.silence_s
                └─ max-time check reads self._current_profile.max_s

t=finalize      silence/max reached → _finalize_command
                │
                ├─ snapshot self._matched
                ├─ datalog.capture(uid, audio, reason, ...)
                ├─ play _BEEP_DONE
                ├─ S_LISTENING (immediately — next wake can fire)
                └─ Thread(_dispatch_audio, audio, uid, matched)

t=finalize+ε    Pipeline.process_command(audio, uid, match=matched)
                │
                ├─ STT on FULL audio (~0.5-3s depending on length)
                ├─ datalog.stt(uid, text, ...)
                │
                ├─ if match is not None:    ← mid-flight match
                │  └─ _dispatch_trigger(text, match, ...) ──────► DONE
                │
                └─ _classify_intent_with_path(text)
                   │
                   ├─ Layer 1: _open_app_shortcut(text)  ── regex
                   │  HIT  → legacy intent dict ("intent": "open_app", ...)
                   │  MISS → continue
                   │
                   ├─ Layer 2: client.skill_classify(text)  ── gemma
                   │  HIT  → _build_skill_intent(skill, text)
                   │         returns ("intent": "skill", "skill_match": ...)
                   │  "none" → continue
                   │
                   └─ Layer 3: client.intent_fast(text)  ── gemma + Qwen
                      returns legacy intent dict (note/calendar/...)

t=...           dispatch routing in process_command:
                │
                ├─ if intent_name == "skill" → _dispatch_trigger(...)
                └─ else → HANDLERS[intent_name](params)

t=...           datalog.dispatch(uid, intent, ok, result, duration_ms)
                AppHelper.callAfter(_remove_utterance_item)
```

## Stages in detail

### Wake detection — [`wake_listener.py`](../src/localai/wake_listener.py)

- **Model**: `openWakeWord` ONNX, default `hey_jarvis`. Configurable via `wake.word`.
- **Threshold**: `wake.threshold` in `~/.config/localai/config.yaml` (currently 0.20).
- **Cadence**: 80ms frames at 16kHz (sounddevice RT thread, openWakeWord native frame).
- **Cooldown** after a finalize: 0.6s (`_WAKE_COOLDOWN_S`) to prevent self-retrigger from leftover mel energy.
- **Logging**: `[wake] score=0.42 (threshold=0.20)` for any score ≥ 0.05 — tune threshold from these.

### Capture — [`wake_listener.py:_tick_armed`](../src/localai/wake_listener.py)

- **Profile**: `CaptureProfile(silence_s, max_s)` — instance attribute, can be swapped mid-flight.
- **Default**: from `wake.silence_duration` (1.2s) and `wake.max_command_duration` (30s).
- **Voice detection**: Silero VAD (threshold 0.3) OR RMS floor (0.01). Either condition sets `_heard_voice=True`.
- **Finalize triggers**: silence_s of post-voice silence, OR max_s elapsed (timeout), OR explicit cancel.
- **Mid-flight trigger**: at samples ≥ 1.5s AND `_heard_voice`, spawns worker for prefix-STT.

### Mid-flight trigger detection — [`pipeline.py:match_trigger`](../src/localai/pipeline.py)

Currently matches **only** dictation. Hardcoded regex:

```python
_DICTATION_RE = re.compile(
    r"^\s*(?:d[yiu]kt\w*|dictat\w*|start\s+dictation)\b[\s,:.\-]*",
    re.IGNORECASE,
)
```

Three stem variants tolerate Whisper mishears on short prefixes
(`Dyktuj` → `Duktuj` / `Diktuj` observed in real audio).

On hit:
- `self._current_profile = skill.capture` (silence=4s, max=180s from `dictation.md`)
- `self._matched = TriggerMatch(...)` — threads through to dispatch

Why only dictation? **Because it needs lenient capture *before* finalize.**
Every other skill is short-form and runs through the post-STT classifier
(see Layer 2 below) — no per-skill regex needed.

### STT — [`pipeline.py`](../src/localai/pipeline.py) → server `/transcribe`

- **Backend**: mlx-whisper with `whisper-large-v3-turbo`, language=pl.
- **Server-side**: variants cached by (backend, model); each variant has its own lock.
- **Latency**: ~0.7s for short clips, ~3s for 30s audio (warm).
- **Reused twice per dictation**: once for prefix (1.5s audio, ~200ms), once for full audio.

### Three-layer classifier — [`pipeline.py:_classify_intent_with_path`](../src/localai/pipeline.py)

| Layer | What | Latency | When it wins |
|---|---|---|---|
| 1. `_open_app_shortcut` regex | `Otwórz/Uruchom/Open <app>` | sub-ms | >50% of voice commands |
| 1.5. register-machine grammar | Prompt-register opcodes ([docs/registers.md](registers.md)) | sub-ms | "rejestr/register/schowek" commands |
| 2. gemma `choice` over skills | All registered skills + "none" | ~500ms warm | Skill-driven actions |
| 3. `/intent_fast` → `/intent` | Legacy intent vocabulary | ~1-15s | Calendar, reminder, message, etc. |

#### Layer 1: `_open_app_shortcut`

Single regex matches `(otwórz|uruchom|włącz|otwiera|open|launch|start|run) <name>`.
Returns legacy intent dict, dispatched by `HANDLERS["open_app"]`. The handler
resolves the spoken name against the installed-app list (`/Applications`,
`/System/Applications`, …), cheapest first:

1. **Exact name match** — no model at all.
2. **Server `/apps/select`** ([`app_select.py`](../src/localai/app_select.py)),
   a hybrid:
   - a **bge-m3 embedding head** — logistic regression over
     [`app_examples.yaml`](../src/localai/app_examples.yaml) plus every
     installed app's own name, with an explicit NONE class — answers when its
     probability is ≥ `app_select_threshold` (0.3). ~25ms.
   - otherwise **gemma** (`llm_intent_fast_model`) picks from the list via an
     oMLX `choice` constraint. ~800ms.

   Unreachable server → gemma from the menu bar directly.
3. `open -a <spoken>` — LaunchServices' exact (and localized) name.
4. Spotlight `*name*` — **only when no selector could be asked.** After an
   explicit NONE it used to overrule the selector with something merely
   similar ("klon" → iPhone Mirroring).

Measured on 77 cases (every app name `events.jsonl` had logged, plus
held-out phrasings and non-apps):

| | right | wrong app opened | gemma calls |
|---|---|---|---|
| gemma alone | 63 | 5 | 77 |
| hybrid | 72 | 0 | 20 |

Thresholding raw cosine similarity instead does not work: every short phrase
is ~0.6 similar to *some* app, and 12 of 15 non-apps opened one. The trained
NONE class is what lets "Otwórz drzwi" stop at the head. The result line in
`events.jsonl` records which selector decided (`match for 'klody', embed
p=0.88`), which is the data to recalibrate the threshold on.

Adding a spoken form is a line in `app_examples.yaml` (or the per-machine
`~/.config/localai/app_examples.yaml`); both are re-read per request and the
head refits on change — no restart. The encoder is 2.3GB resident in the
server and warms in the background at startup; `app_select_embedder: ""`
turns the head off.

#### Layer 2: gemma `/skills/classify` — [`server.py`](../src/localai/server.py)

Server endpoint takes user text + loaded skill registry, builds prompt:

```
You classify a voice command into one of:
- translate: <description from translate.md>
  examples: "przetłumacz to", "translate this", ...
- rephrase: <description>
  examples: ...
- ...
- none: when no skill above clearly applies
```

Then `oMLX choice constraint` over `[skill_names..., "none"]` — gemma picks one.
Server-side: `~500ms warm`, `~3-5s cold` (first call after restart).

If `none`, caller falls through to Layer 3.

If a skill name returned, `_build_skill_intent` wraps it as
`{"intent": "skill", "skill_match": TriggerMatch(...)}` — same shape as
mid-flight matches, dispatched through the same `_dispatch_trigger` path.

#### Layer 3: legacy `/intent_fast` → `/intent`

Pre-skills intent vocabulary: `note`, `reminder`, `calendar`, `message`,
`email`, `timer`, `alarm`, `search`, `open_app`, `weather`, `system`, `speak`.
Routes through `HANDLERS[intent]` (osascript, Shortcuts, etc.).

### Dispatch — three kinds

#### `_dispatch_trigger` (skill path) — [`pipeline.py`](../src/localai/pipeline.py)

Used by both mid-flight matches and gemma-classified skills.
Reads `dispatch.kind` from skill frontmatter:

| kind | What it does | Output |
|---|---|---|
| `note` | `HANDLERS["note"]({"title": "Voice note <ts>", "body": <stripped>})` | macOS Notes.app |
| `dictation` | `pbcopy` of stripped text | clipboard + notification |
| `llm` | `_handle_llm_skill` — collect inputs, render prompt, LLM call, route output | per-skill `output:` |

#### `_handle_llm_skill` (kind=llm)

1. **Collect inputs** from `dispatch.inputs:` — only what's declared:
   - `transcript`: user's words after trigger prefix
   - `clipboard`: `pbpaste` — from the **wake-time snapshot** when present
     (see below), live otherwise
   - `selection`: selected text at wake time — AX `AXSelectedText` first,
     synth-⌘C fallback (only when AX is trusted but empty, e.g. Chromium);
     empty/unavailable → falls back to `clipboard`. Needs the menu-app
     python to be Accessibility-trusted; degrades to clipboard without it.
   - `frontmost`: frontmost app + front window title (`"App — Title"`,
     `selection.read_frontmost`; window title needs the Accessibility
     grant, degrades to bare app name without it). Snapshotted at wake
     time like clipboard/selection (`Pipeline.wants_frontmost_snapshot`).

   **Wake-time snapshot** ([`selection.py`](../src/localai/selection.py)):
   WakeListener freezes clipboard+selection the moment the wake word
   fires (daemon thread, never blocks the audio callback) and threads
   the dict through `process_command → _dispatch_trigger →
   _handle_llm_skill`. This closes the race where copying the *next*
   snippet during the 2-8s STT/classify window of the previous command
   contaminated it. Rule: what you had when you summoned the assistant
   is what you meant. The selection tier only runs when some active
   skill declares `selection` (`Pipeline.wants_selection_snapshot`).
2. **Render template**: `body` from skill markdown, substitute `{transcript}`, `{clipboard}`, `{frontmost}`.
3. **Call LLM**: `client.llm()` → server `/llm` endpoint → currently configured `llm_remote_model` (Qwen 32B). Per-skill backend selection is future work.
4. **Route output** based on `dispatch.output:`:
   - `clipboard` → `pbcopy` + brief notification
   - `notification` → full response in macOS notification (≤200 chars)
   - `clipboard+notification` → both
   - `speak` → Piper TTS via server `/tts`, played async
   - `inbox` → POST `/inbox/add` (server-side queue, reviewed later at
     `http://127.0.0.1:8765/inbox`) + brief "queued" notification. For
     background skills that must not interrupt what the user is doing —
     e.g. reading: copy snippet, say "zrób fiszkę", keep reading. Falls
     back to `pbcopy` if the server is unreachable.
   - (extensible: `append-to-vault` — not yet implemented)

#### `HANDLERS[intent]` (legacy path) — [`cli_dispatch.py`](../src/localai/cli_dispatch.py)

Direct mapping from intent name to Python function. Each handler does its
own thing (osascript, shortcuts run, file write). Returns a status string
that lands in `events.jsonl` for the audit trail.

## Skill system

### Where skills live

| Tier | Path | Override priority |
|---|---|---|
| Built-in | `src/localai/skills_builtin/*.md` | base |
| User | `~/.config/localai/skills/*.md` (or `LOCALAI_SKILLS_DIR`) | overrides built-in by `name:` |

`SkillRegistry` polls both paths every 2s for mtime/size changes — edit
a skill markdown, save, next utterance picks up new behavior. Zero
restarts.

### Frontmatter schema

```yaml
---
name: translate              # required, unique
description: ...             # required, fed to gemma classifier
triggers:                    # optional, used as gemma examples
  - "przetłumacz to"
  - "translate this"
capture:                     # mostly informational — only dictation
  silence_s: 1.5             # uses this; everything else gets default
  max_s: 8.0                 # profile from config.yaml
dispatch:                    # required
  kind: llm                  # note | dictation | llm
  inputs: [transcript, clipboard]    # only for kind=llm
  output: clipboard+notification     # only for kind=llm
permissions:                 # required, validated against dispatch
  - llm.complete
  - clipboard.read
  - clipboard.write
  - notify
---

(markdown body — for kind=llm this is the prompt template;
 placeholders {transcript}, {clipboard}, {frontmost} are substituted at runtime)
```

### Permissions

Computed by `skills.required_permissions(dispatch)` based on `kind` +
`inputs:` + `output:`. Validated against the skill's declared
`permissions:` list.

| kind | base required | dynamic (kind=llm) |
|---|---|---|
| `note` | `notes.create`, `notify` | — |
| `dictation` | `clipboard.write`, `notify` | — |
| `llm` | `llm.complete` | `clipboard.read` (if inputs has clipboard), `selection.read`+`clipboard.read` (if inputs has selection — clipboard is its fallback), `clipboard.write` (if output has clipboard), `notify` (if output has notification), `inbox.write`+`notify` (if output has inbox), `frontmost.read`, `vault.write`, `tts.synthesize` |

Currently **warn-only** — missing permissions log a warning but skill
runs. Will become hard-refuse when a community skill marketplace lands.

### Hot reload

`SkillRegistry._watch_loop` polls every 2s. On any add/remove/modify:

1. Rescan both directories.
2. Parse each `*.md` file (frontmatter + body).
3. Compile triggers (regex with stem `*` support and `że`/`that` consumption).
4. Sort triggers by length desc (greedy: longer phrase wins).
5. Replace `_skills` and `_compiled` atomically under lock.

Logged as `[skills] loaded N skills (M triggers): name1, name2, ...`.

## Latency budgets

Warm path on user's M-series Mac, mlx-whisper-turbo, gemma 4B, Qwen 32B
via llama.cpp `--cache-reuse 256`. Times measured end-to-end from end of
speech to action complete.

| Command | STT | Classify | Dispatch | Total |
|---|---|---|---|---|
| "Otwórz Slack" | 0.5s | sub-ms (regex) | 0.1s | **~0.7s** |
| "Przetłumacz to" | 0.6s | 0.5s (gemma) | 6-10s (LLM) | **~7-12s** |
| "Zanotuj że X" (mid-flight matched) | 1-3s | 0 (mid-flight) | 0.1s (Notes.app) | **~1.5-3.5s** |
| "Dyktuj X X X..." (mid-flight matched) | 2-5s | 0 (mid-flight) | 0.05s (pbcopy) | **~2-5s** |
| "Co to za błąd" (gemma → explain-error) | 0.6s | 0.5s | 5-8s (LLM) | **~6-9s** |
| "Dodaj do kalendarza X" (legacy) | 0.6s | 5-15s (gemma+Qwen) | 0.5s | **~6-16s** |
| Cold gemma classify | + 3-5s on first call after restart | | | |

Cold start budget after `launchctl kickstart -k`: ~30s for full warm-up
(Whisper turbo, gemma, Qwen 32B all load on first request).

## Observability

### `events.jsonl` event types

Per-utterance, joined by `uid` (monotonic counter persisted to
`~/.local/share/localai/data/.next_uid`).

| Type | Written by | Fields |
|---|---|---|
| `wake_suppressed` | `WakeListener` | score |
| `capture` | `WakeListener._finalize_command` | uid, audio (path), samples, duration_s, reason, heard_voice, vad_max, rms_max, audio_peak, wake_score |
| `stt` | `Pipeline.process_command` | uid, text, duration_ms, backend |
| `trigger_miss` | `WakeListener._run_trigger_detection` | uid, prefix_text, prefix_duration_s, skill_count |
| `intent` | `Pipeline.process_command` | uid, text, intent, english, params, path (shortcut/skill/server/local), duration_ms |
| `dispatch` | `Pipeline.process_command` and `_dispatch_trigger` | uid, intent (e.g. `skill:translate`), ok, result, duration_ms |

Annotations land in a separate `annotations.jsonl`, joined by `uid`.

### `/annotate` UI

`http://127.0.0.1:8765/annotate` — last 100 utterances, audio playback,
fix-form. Three panels at top:

- **Skill activity (last 7d)**: per-skill `fired` / `→fixed` / `fixed→` counts.
- **Trigger misses**: total count + 5 most recent prefix samples.
- **Confusion pairs**: recent annotations where `expected_skill` differs from original.

The "Fix..." form has two dropdowns — legacy intent (for `/intent_fast` rows)
and expected skill (for skill rows). Setting `expected_skill` on a
formerly-skill row records a confusion pair.

### `/annotate/stats?days=7`

JSON summary of skill activations, misses, and confusions. Used by the
UI panels but also queryable directly for dashboards or weekly review.

### `/skills`

Lists currently-loaded skills with name, description, triggers, dispatch
kind, permissions. Drives the annotator's expected-skill dropdown and
makes the registry inspectable.

## Adding a new skill

### LLM-driven (most common case)

1. Create `~/.config/localai/skills/<name>.md`:

```markdown
---
name: my_skill
description: One-line description of what this does. The classifier
  reads this — be specific about when it should fire.
triggers:
  - "literal phrase user might say"
  - "another phrase"
dispatch:
  kind: llm
  inputs: [transcript, clipboard]
  output: clipboard+notification
permissions:
  - llm.complete
  - clipboard.read
  - clipboard.write
  - notify
---
Prompt template here. Use placeholders:
- {transcript} — what the user said after the trigger prefix
- {clipboard} — pbpaste content
- {frontmost} — frontmost macOS app + front window title ("App — Title")

Reguły:
- Be specific about output format.
- "Return only the result, no preamble."
```

2. Save. Within 2s the registry hot-reloads, `[skills] loaded N+1 skills`
   appears in `/tmp/localai-app.log`.
3. Speak a triggering phrase. Gemma will classify and dispatch.
4. If it doesn't fire, check:
   - `[skills.classify] in='...' → none` in `/tmp/localai-server.err.log` —
     improve `description:` so gemma understands intent.
   - `[skills] parse error: ...` — frontmatter syntax.

### Deterministic (no LLM)

Use `kind: note` (writes to Notes.app) or extend the dispatch logic in
`pipeline._dispatch_trigger` to handle a new `kind`. Add corresponding
permission requirements to `skills._DISPATCH_PERMISSIONS` and handler
logic to `_dispatch_trigger`'s match arms.

### Micro-optimization (regex shortcut)

When a skill is **so common** OR needs **lenient capture from the start**:
add a regex in `pipeline.py` (next to `_OPEN_APP_RE` and `_DICTATION_RE`)
and wire it in. Currently only justified for two cases (`open_app` —
half of all commands, `dictation` — needs mid-flight profile switch).
Anything else: just write the markdown.

## Decision tree: where does a new feature go?

```
Is it a single-shot voice command?
│
├─ YES, and uses an LLM to transform input → output
│  └─► LLM skill (kind: llm). Markdown only.
│
├─ YES, and creates/sends something native (Notes, calendar, mail)
│  ├─ Already in HANDLERS (legacy intent vocab)?
│  │  └─► Add as kind=<intent> in skill markdown OR keep using legacy
│  └─ New action type?
│     └─► Add HANDLERS function, then skill markdown with new kind
│
├─ YES, but called >50% of the time with same surface form
│  └─► Add regex shortcut in pipeline.py (like _open_app_shortcut)
│
└─ NO — it's a long-running monologue / dictation
   └─► If trigger phrase exists: skill with mid-flight regex
       (today only "dictation" qualifies)
       Else: separate hotkey path (Cmd+Shift+D — TODO)
```

## Files to know

| File | Role |
|---|---|
| [`wake_listener.py`](../src/localai/wake_listener.py) | openWakeWord + Silero VAD + audio capture state machine + mid-flight trigger spawn |
| [`pipeline.py`](../src/localai/pipeline.py) | Three-layer classifier, dispatch routing, LLM skill execution, regex shortcuts |
| [`skills.py`](../src/localai/skills.py) | `Skill` dataclass, frontmatter parser, `SkillRegistry`, hot-reload watcher, permission logic |
| [`registers.py`](../src/localai/registers.py) | Prompt-register machine: `RegisterFile`, voice-grammar parser, opcode executor ([docs/registers.md](registers.md)) |
| [`server.py`](../src/localai/server.py) | FastAPI: `/transcribe`, `/llm`, `/intent_fast`, `/intent`, `/skills`, `/skills/classify`, `/skills/run`, `/annotate*`, `/registers*`, `/inbox*` |
| [`client.py`](../src/localai/client.py) | HTTP client wrappers for menu app → server |
| [`cli_dispatch.py`](../src/localai/cli_dispatch.py) | Legacy `HANDLERS` dict (note, calendar, message, ...) |
| [`datalog.py`](../src/localai/datalog.py) | events.jsonl + annotations.jsonl writers/readers |
| [`app.py`](../src/localai/app.py) | rumps menu bar, wires WakeListener ↔ Pipeline |
| [`inbox.py`](../src/localai/inbox.py) | `InboxStore` — JSONL journal of background-skill results (`output: inbox`), folded on read |
| [`inbox_ui.py`](../src/localai/inbox_ui.py) | `/inbox` web console HTML — skill-agnostic review queue, Anki TSV export for flashcard-shaped responses |
| `skills_builtin/*/SKILL.md` | shipped skills, one directory per skill (voice-note, dictation, translate, rephrase, summarize-clipboard, fix-grammar, explain-error, ask, reply, assumptions, key-points, name-concept, next-action, steelman, en-flashcard, explain-snippet, fact-check) |
| [`config.py`](../src/localai/config.py) | `AppConfig` + YAML loading from `~/.config/localai/config.yaml` |

## Per-skill LLM backend

Skills opt into a non-default LLM via `backend:` in frontmatter. Resolved
by [`pipeline._resolve_skill_backend`](../src/localai/pipeline.py).

| Label    | Where                          | Latency (warm)    | Cost  | Use for |
|----------|--------------------------------|-------------------|-------|---------|
| (unset)  | local 32B (`llm_remote_model`) | 5-15s             | $0    | reasoning, long generation |
| `gemma`  | local small (`llm_intent_fast_model`) | 1-3s       | $0    | short transformations |
| `haiku`  | Anthropic Messages API (cloud) | typically <1s     | per-token | latency-critical / quality-critical |

Cloud routing in `/llm`:

- Pipeline calls `client.llm(..., model=<id>, backend=<route>)`.
- Server checks `req.backend == "haiku"` first; on hit, delegates to
  [`llm_anthropic.call_anthropic`](../src/localai/llm_anthropic.py) with
  `model_id` (defaults to `config.models.llm_haiku_model`).
- API key resolution: `LOCALAI_ANTHROPIC_KEY` env → `ANTHROPIC_API_KEY` env
  → `models.anthropic_api_key` config. LaunchAgent doesn't see shell rc, so
  in production the env var is set by [`run-localai.sh`](../run-localai.sh),
  which reads the key from the macOS Keychain and execs the server (see
  CLAUDE.md > Server launcher).
- Per-call telemetry: server logs `[anthropic] call model=... 0.620s
  in_tok=423 out_tok=87 stop=end_turn key_src=env-anthropic` to
  `/tmp/localai-server.err.log` so you can audit cost without a separate
  dashboard.

## What's deliberately NOT in this pipeline (yet)

- **Hard refuse on missing permissions** — currently warn-only.
- **Conversational state across utterances** — every command is
  independent; no "follow-up" turn handling.
- **Hotkey-driven dictation** — `config.yaml` has `hotkeys.dictation`
  but it's not wired. Wake-word path is the only voice input today.
- **`append-to-vault` output sink** — declared in the schema, not yet
  implemented in `_handle_llm_skill` (`speak` and `inbox` are).
- **Embedding-based skill classifier** — gemma `choice` is the planned
  upgrade if the registry grows beyond ~30 skills (semantic match
  becomes ambiguous, embedding kNN handles it more naturally). Today
  gemma at 7 skills runs sub-second warm — no immediate need.
