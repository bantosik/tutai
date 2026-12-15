# LocalAI — operator's guide

Quick reference for running, restarting, and debugging the menu-bar app +
its companion server. Aimed at the developer (you), not end users.

## Architecture

Two long-running processes per user session:

1. **`com.localai.server`** (LaunchAgent) — FastAPI on `127.0.0.1:8765`.
   Hosts STT/LLM/TTS/intent endpoints, plus the `/annotate` web UI.
   Already installed; plist at `~/Library/LaunchAgents/com.localai.server.plist`.

2. **`com.localai.menubar`** (LaunchAgent) — `python -m localai`. The
   menu-bar UI + always-on wake-word listener. Installed by
   `scripts/install.sh`; plist at `~/Library/LaunchAgents/com.localai.menubar.plist`.
   Talks to the server via `LOCALAI_SERVER=http://127.0.0.1:8765`.

A third process is `omlx serve` on `:5555` (the inference server). Started
manually or via Homebrew services — not managed by this repo.

For the voice-command pipeline (wake → capture → classify → dispatch),
the skill system, and latency budgets per command type, see
[`docs/pipeline.md`](docs/pipeline.md).

A fourth surface is the **Stream Deck plugin**
(`clients/streamdeck/`, UUID `com.localai.registers`) — a pure HTTP
client of the server's `/registers/state` + `/registers/press`
endpoints. The register command builder ("composer",
`src/localai/composer.py`) is global server-side state shared by the
deck and the `/registers` web console. See
[`docs/registers.md`](docs/registers.md) and
[`clients/streamdeck/README.md`](clients/streamdeck/README.md).

## Writing documentation

Write README, config comments and `--help` text for someone who has just
cloned the repo on a fresh Mac and knows none of its history. Before
committing a doc change, reread it as that person and fix anything that:

- explains a thing by what it used to be ("as before X existed", "is an
  extra now", "no longer …") — say what it is and what to do instead;
- names this repo's internal terms (intent routes, the embedding head,
  `preload`, a vault's own workflow like do-druku) without saying in plain
  words what they do for the user;
- tells an existing install what changed but leaves a new user without the
  decision they need to make (which option, how to tell, what to run).

History belongs in commit messages and, for operators, in this file.

## Memory profiles

`profile: small | large` in config.yaml (presets in `config.PROFILES`)
fills in the model choices and `server.preload`; explicit values win. No
key = no preset: only the dataclass defaults, which suit no one, so the
example config always carries a profile. `small` runs gemma for both LLM
routes, no bge-m3 head, preloads only Whisper (~7GB, 16GB Mac). `large` is
the big machine: Qwen2.5-32B + gemma, bge-m3 warmed (~27GB, 36GB+).
`localai-doctor` warns when the profile outgrows the RAM. README >
Memory profiles has the table and the fresh-Mac install.

## Server launcher — `run-localai.sh`

`com.localai.server`'s plist execs [`run-localai.sh`](run-localai.sh)
rather than the server binary directly. The script's only job is to pull
`ANTHROPIC_API_KEY` out of the macOS Keychain and `exec` the server with
it in the environment:

```bash
ANTHROPIC_API_KEY="$(security find-generic-password -a "$(id -un)" -s ANTHROPIC_API_KEY -w)"
```

The key used to live inline in the plist, which is world-readable at
`0644` — a live API key in a file any process on the machine can read.
launchd sees neither shell rc nor `config.yaml`, so an env var it sets
itself was the only other option.

The key is optional. Without one the server still starts, and only skills
with `backend: haiku` fail.

Two things that will bite:

- **The script must be executable.** launchd execs it directly, and
  `KeepAlive true` turns a failed exec into a respawn loop rather than a
  visible error.
- **`launchctl kickstart -k` does not reload an edited plist.** launchd
  caches the loaded copy, so editing the file changes nothing until you
  `bootout` and `bootstrap` it. A bootstrap immediately after a bootout
  can lose a race and fail with `Input/output error`; just run it again.

```bash
launchctl bootout gui/$(id -u)/com.localai.server
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.localai.server.plist
```

Verify with `make doctor`, and confirm the key really comes from the
Keychain by checking that the loaded job carries no key of its own:

```bash
launchctl print gui/$(id -u)/com.localai.server | grep -c ANTHROPIC_API_KEY
```

## Install / uninstall

```bash
scripts/install.sh      # writes plists, bootstraps + kickstarts agents
scripts/uninstall.sh    # bootouts + removes plist
```

`install.sh` is idempotent — re-run it after pulling new code or editing
config to pick up changes.

On a fresh Mac it also writes the server's plist. An existing one is left
alone, so hand-added environment variables survive. Keyboard and mouse
shortcuts are a separate step, `clients/karabiner/install.py`; an agent
setting them up should follow
[`clients/karabiner/AGENT.md`](clients/karabiner/AGENT.md).

## Restart commands

After a code change to anything inside `src/localai/`:

| What changed                         | Restart                                                    |
|--------------------------------------|------------------------------------------------------------|
| `app.py`, `wake_listener.py`, `pipeline.py`, `cli_dispatch.py`, `intent_prompts.py`, `datalog.py` | menu bar |
| `server.py`, `registers_ui.py`, `composer.py`, `inbox.py`, `inbox_ui.py`, `intent_prompts.py`, `workflows.py`, `vault.py`, anything imported by the server | server |
| `intent_prompts.py`, `registers.py`, `selection.py`, `app_select.py` (used by both) | both                          |
| `clients/streamdeck/src/*`             | `cd clients/streamdeck && npm run pack && open com.localai.registers.streamDeckPlugin` (reinstalls the deck plugin) |
| `~/.config/localai/config.yaml`      | both                                                       |

This table is encoded in `scripts/which_agents.py`, which is the source of
truth — `scripts/deploy.sh` and the Claude Code PostToolUse hook both read it,
so neither depends on anyone remembering the table. Prefer:

```bash
scripts/deploy.sh          # restart only what your changes affect, then verify
```

Manual equivalents:

```bash
# Menu bar (com.localai.menubar)
launchctl kickstart -k gui/$(id -u)/com.localai.menubar

# Server (com.localai.server)
launchctl kickstart -k gui/$(id -u)/com.localai.server

# Both at once
launchctl kickstart -k gui/$(id -u)/com.localai.server && \
launchctl kickstart -k gui/$(id -u)/com.localai.menubar
```

## Development workflow (run interactively)

When iterating on menu-bar code, you don't want launchd respawning the
agent every time you `pkill` it. Bootout the agent first, then run
manually:

```bash
launchctl bootout gui/$(id -u)/com.localai.menubar    # stop launchd-managed instance
.venv/bin/python -m localai                            # run in foreground
# … iterate … ctrl+C when done …
scripts/install.sh                                     # restore launchd-managed
```

Single-instance lock at `~/.local/share/localai/app.lock` prevents two
instances running at once. Manual `python -m localai` while the agent is
loaded fails fast with a clear message.

## Checks and operations

Four entry points, in the order you reach for them:

| Command | When | What |
|---------|------|------|
| `make check` | constantly, while developing (~1s) | ruff + tests, minus the `slow` marker. Also fires from the Claude Code Stop hook. |
| `make ci` | end of a work session | The full gate. **This is exactly what `.github/workflows/ci.yml` runs** — the workflow only checks out, installs, and calls `scripts/ci.sh`. |
| `make doctor` | after install, or when the app misbehaves | Is this machine set up to run LocalAI *right now*: bundle linkage + freshness + signing identity, both agents running and not crash-looping, server reachable, model paths present, config parses, log sizes — plus, when `llm_backend: remote`, that **oMLX** is listening and holds the models `llm_remote_model`/`llm_intent_fast_model` name. oMLX is verified, never provisioned (it is a separate Homebrew service with its own 45GB model store), and probed **without credentials**: an unauthenticated 401 already proves it is up, so doctor never reads `~/.omlx/settings.json`'s `auth` block. Exits non-zero on any failure; `scripts/install.sh` runs it automatically. Add `--full` to probe the microphone. |
| `make types` | when touching typed code | pyright in `standard` mode, gated on a **ratchet**: `typing-baseline.json` records the per-file error count this repo tolerates, and `scripts/typecheck.py` fails only when a count *grows*. New code must be clean; existing debt can only shrink. After fixing something, `make types-update` re-records it. Included in `make ci`. |
| `make monitor` | from time to time | `localai-logscan --since-last` — normalises log lines into shapes, subtracts a documented allowlist of benign patterns, and reports what is left: tracebacks, crash loops, and anything unexpected. Only shows what is new since the previous run. Now also scans `~/Library/Logs/vmpipeline.log`; a JSON line carrying an `event` is shaped by `stage level event`, so one broken recording retried three times is one finding with a count rather than three unrelated ones. |

**Running CI locally**: `scripts/ci.sh` *is* CI, so `make ci` answers the
question exactly. `act` cannot run the workflow — it executes jobs in Docker
Linux containers and there is no macOS image, while this suite needs macOS
(rumps/pyobjc, CoreAudio, `/System/Library/Sounds`, `afplay`, `osascript`).

**Typing**: ~94% of functions already carry return annotations, so pyright at
`standard` mode was cheap to adopt — it found three latent `NameError` bugs
(a name bound only on one branch, then used on another; the same shape as the
`localai-ocr --copy` crash fixed in `fc61bfd`) and one `Protocol` that omitted
a method its callers use. The ~30 remaining errors are friction with untyped
third-party libraries (llama-cpp's overloaded returns, mlx-whisper's loose
dict, silero's `SparseTensor`) and are recorded in the baseline rather than
suppressed — a suppression is indistinguishable from a hidden bug. pyobjc
import sites carry narrow `# pyright: ignore[reportAttributeAccessIssue]`
comments because those bindings are generated dynamically and cannot be typed.

Test markers: `slow` (real subprocess or sleep), `macos` (needs macOS
frameworks or system files), `hardware` (touches real devices — never run
unattended). `make check` excludes `slow`; `make ci` runs everything.

## Claude Code hooks

`.claude/settings.json` (committed; `.claude/settings.local.json` stays
personal and gitignored) wires three advisory hooks — all exit 0 and never
block:

- **PostToolUse** → `.claude/hooks/lint-changed.sh` — ruff on just the edited file.
- **PostToolUse** → `.claude/hooks/restart-reminder.sh` — names the agent that
  change needs restarted, via `scripts/which_agents.py`.
- **PostToolUse** → `.claude/hooks/typecheck-changed.py` — pyright on the edited
  file (~0.7s), reporting only errors *beyond* its `typing-baseline.json` entry.
- **Stop** → `.claude/hooks/fast-check.sh` — runs `scripts/check.sh`, silent
  unless something fails.

## Concurrency in the menu app

Spoken commands run concurrently, bounded by
`pipeline.MAX_CONCURRENT_COMMANDS` (4). They used to serialise completely:
a lock was held across the whole of `process_command` — STT, classification
and dispatch together — so every command waited for every other regardless
of whether they shared anything.

The cost was measurable in `events.jsonl`. `"Run Whatsapp"` did 673ms of
work (488ms STT, **0ms** classification via the regex shortcut, 185ms
osascript) and waited **29.5 seconds** for its STT to start, behind an
`explain-snippet` whose 32B generation it shared no resource with.

What actually needs serialising is narrow, and now that is all that is:

- **In-process models.** `SpeechToText` and `LLMInference` are not
  thread-safe. `_model_guard()` takes `_model_lock` only when
  `server_url` is unset; in server mode both are stateless HTTP shims and
  the guard is a `nullcontext`.
- **The register machine.** `_dispatch_register` is the one dispatch that
  touches shared mutable pipeline state — `_register_last`, and the
  read-modify-write an APL performs over the register file. It takes
  `_register_lock`, against other register ops only.

Everything else — `open_app`, note, dictation, `kind: llm` skills — shares
nothing and no longer waits. Inputs were already protected independently:
the wake-time clipboard/selection snapshot means a command in flight
cannot be contaminated by what a later one copies. Outputs are not
ordered: two clipboard-writing skills finishing together race, and the
last writer wins — which is what happened before too, just in speech
order rather than completion order.

`tests/test_pipeline_concurrency.py` pins both directions from one
fixture: concurrent in server mode, serialised in local mode. A
regression to whole-command locking fails the first.

## Push buttons — capture without the wake word

[`buttons.py`](src/localai/buttons.py): a Quartz event tap in the menu
app maps two mouse buttons (or F13–F20, for mouse software that can
only send keys) onto `WakeListener.request_capture`:

| Action | Default | What it starts |
|---|---|---|
| `dictation` | `key:f18` | a capture already marked as the `dictation` skill — its 180s/4s-silence profile from the first sample, no "dyktuj" needed; the transcript is pasted at the cursor and left on the clipboard (`dictation_paste: false` = clipboard only, like a spoken dictation) |
| `command` | `key:f19` | an ordinary capture — prefix detection and the classifier decide, exactly as after the wake word |

Pressing either while a capture runs **stops it** — the way to end a
long dictation without waiting out the silence window. **Holding** one is
push-to-talk: while it is down a pause does not end the capture, and
letting go does. Under `buttons.HOLD_S` (0.6s) it was a tap. The release
goes through `finish_capture`, which never *starts* a capture, so a
release after the capture already ended cannot open a new one.

**Pause Listening turns off the wake word only.** A button pressed while
paused opens the mic for that one capture and closes it again, so the
orange indicator shows only while recording. `_stream_lock` guards opening
and closing and is never taken while holding `_lock`: closing waits for the
audio callback, which needs `_lock`. A
Bluetooth headset sends exact zeros for the first 0.5-1.6s after opening,
so the capture, and the start sound, wait for the first real sample
(`_mic_is_live`, at most 3s). Speech before the sound is lost.

Configure under
`buttons:` in `config.yaml` (`enabled`, `dictation`, `command`,
`dictation_skill`, `dictation_paste`, `dictation_silence_s` — 0 keeps the skill's 4s; 2s was tried and cut off thinking pauses — `swallow`); a bad binding logs `[buttons] disabled:`
and leaves the wake word alone.

The request is consumed on the audio thread, like `cancel()`, so the
state machine keeps a single owner. A preset match also skips prefix
detection: the button already said what the capture is.

F18/F19 are the defaults because no keyboard has them: Karabiner-Elements
turns a shortcut or a mouse button into one
([`clients/karabiner/`](clients/karabiner/README.md)), so the binding
lives in one remapper rather than competing with it. `mouse:<n>` binds a
button directly — 2 middle, 3 back, 4 forward — at the cost of
swallowing that button everywhere.

`swallow` needs Accessibility. Without it the tap falls back to
listen-only (`[buttons] installed (listen-only)` in the log) and the
side button is *also* Back/Forward in whatever app is under the cursor.

## Logs

| File                              | What's there |
|-----------------------------------|--------------|
| `/tmp/localai-app.log`            | menu-bar app stdout+stderr (wake events, icon state, timing, tracebacks) |
| `/tmp/localai-server.err.log`     | server stderr (timing, intent classifications, dispatch results) |
| `/tmp/localai-server.out.log`     | server stdout (uvicorn access logs) |
| `/tmp/localai-dispatch.log`       | per-action dispatcher trace (osascript calls, results) |
| `~/.omlx/logs/server.log`         | oMLX server log |
| `~/Library/Logs/vmpipeline.log`   | voice-memo pipeline (`projects/vmfetch`), one JSON object per line, every line tagged with its stage. Scanned by `localai-logscan` and surfaced in `/status`. |

```bash
tail -f /tmp/localai-app.log /tmp/localai-server.err.log
```

## Data dir

`~/.local/share/localai/data/` (when `data_logging.enabled: true`):

- `events.jsonl` — append-only pipeline events, joined by `uid`
- `annotations.jsonl` — user-supplied ground truth from the `/annotate` UI
- `audio/cmd_<uid>.wav` — captured command audio
- `README.md` — schema documentation

## Annotation UI

Menu bar → **Open Annotator**, or `http://127.0.0.1:8765/annotate`.

- Lists last 100 utterances, newest first
- Per row: ✓ Correct (one click) or ✗ Fix… (transcript + intent + params + note)
- "Export training pairs" downloads `training_pairs.jsonl` with everything
  the user has annotated — ready for fine-tuning or embedding+kNN.

## Status — `/status`

One answer to *what is running, what is queued, what failed, what needs
me*, assembled by [`status.py`](src/localai/status.py) from three sources
that nothing joined before:

| Source | Answers |
|---|---|
| `inbox.jsonl` | lane counts + unread — what is queued, what needs me |
| `launchctl print gui/<uid>/com.systizen.vmpipeline` | `runs` and `last exit code` — is the pipeline alive |
| `~/Library/Logs/vmpipeline.log` | its most recent non-`info` lines — what failed |
| `…/vmtranscribe/failures.jsonl` | recordings past `MAX_ATTEMPTS`: a real dead letter |

`runs` is the heartbeat. The pipeline's own `PIPELINE.md` lists "no
heartbeat" as a limitation — a clean pass writes nothing, so silence in
the log is indistinguishable from a dead agent. launchd counts every
pass including quiet ones, so the counter answers it without the pipeline
having to touch a file. It resets on re-bootstrap and reboot, so read it
as *is this alive*, not as a lifetime total. `wrote …` is only the last
pass that had something to say — a stalled pipeline shows a frozen
counter long before it shows a stale write.

Every source degrades to `None` rather than raising: a machine without
the voice-memo pipeline installed gets a status page about its inbox, not
a 500.

Two surfaces, deliberately not three:

- **`/inbox` strip** — one line under the toolbar; the `failed` group is
  clickable and expands the dead letter plus the last five problems.
  Polls `/status` every 15s.
- **Menu bar** — the *Memos* row (a readout, never clickable) and a count
  on *Open Inbox*. The count is `triage` only, never unread: a menu bar
  that reads 41 when nothing is owed is how a person learns to ignore a
  number. Polls every 30s on a worker thread — `rumps.Timer` fires on the
  main thread and a dead server must not freeze the menu.

## Vaults

Routing destinations and write targets, listed in `config.yaml` under
`vaults:` and modelled by `config.VaultConfig`. Two rules, both there to
stop the registry from lying:

- **Whether a vault is safe to write to is asked, never declared.**
  `is_git()` shells out to `git rev-parse`; there is no config field for
  it. A vault that gains git upgrades with no config edit, and config
  cannot claim history a directory does not have. This is what decides
  whether a write needs a human gate or only an undo affordance.
- **The description belongs to the vault.** `describe()` prefers
  `<vault>/.localai/vault.md` over the config field, so what-belongs-here
  travels with the vault and stays in step with the conventions it
  actually follows. The config field is the fallback for a vault that has
  not written one — and once a vault has, drop it from config rather than
  keeping a second copy to drift.

**A `---` inside frontmatter used to truncate it silently.** The parser
split on the string rather than on a delimiter *line*, so the first `---`
anywhere in the block ended it — including one indented inside a YAML
block scalar, which is an ordinary thing to want in a markdown template a
skill declares. Nothing failed: the truncated text still parsed as YAML
and the skill loaded with the key present and its value quietly empty.
`class-note`'s `append:` was dropped exactly that way.

`vault.md` splits the same way `SKILL.md` does: a `description:` in YAML
frontmatter is the classifier-facing text, the body is for whoever writes
in the vault. Without the split, note-naming conventions end up in the
routing prompt. A file with no frontmatter falls back to its whole text,
and broken frontmatter falls back to the body rather than taking routing
down. `~/tangovault/.localai/vault.md` is the worked example.

An undescribed vault returns an empty description, which a router must
treat as "cannot route here" rather than "routes anything". An empty
`vaults:` list is valid and means there is nowhere to route — the honest
state for a fresh install, and one a router has to be able to express.

Descriptions are load-bearing, not documentation:
[`docs/routing-eval.md`](docs/routing-eval.md) records a model given
undescribed options answering `"AI and technology"` for tango practice
notes. Bare labels are not a classification prompt.

## Outboxes

Labelled folders a skill or workflow drops a finished file into, for
something outside LocalAI to collect ([`outbox.py`](src/localai/outbox.py)).
The inbox is where a result waits for you; an outbox is where it leaves.

```yaml
# config.yaml                       # SKILL.md, under dispatch
outboxes:                           output: outbox        # or clipboard+outbox
  - label: print                    outbox: print         # the label
    path: ~/Outbox/print            filename: "{date}-{slug}.md"   # optional
```

Also declare `outbox.write` under `permissions`. `filename` takes `{date}`,
`{id}` (a timestamp) and `{slug}` (the content's title, or the skill's name
when it has none); the default is `{id}-{slug}.md`. A name ending in
`.pdf` renders the content as Markdown onto A4 ([`pdf.py`](src/localai/pdf.py):
Core Text, no external tools); any other extension saves the text as is.

- **A skill names a label, never a path**, so it can move between machines.
- **Never overwrites** — a taken name gets `-2`. That includes a workflow
  re-run, unlike a vault note: the earlier file may already be in use.
- **Never shows a partial file**, so a folder watcher is safe.
- **Never creates the folder.** A missing one is a typo or an unmounted
  disk. An unknown label or missing folder fails *before* the model call;
  `make doctor` checks both.
- A workflow has one destination: `outbox` cannot be combined with `vault`
  or `inbox` there. Its stage record says `outbox:<label>/<file>`. A
  *global* workflow may use an outbox, since it needs no vault.
- `kind: shell` / `python` skills get the folder as `$LOCALAI_OUTBOX` when
  they set `dispatch.outbox`, for files they write themselves. With
  `output: outbox` the harness saves their stdout instead.

Both agents read `outboxes:` at startup, so restart both after editing it.

## Workflows — `localai-workflow`

```bash
localai-workflow triage              # route library memos to a vault
localai-workflow class-note          # run the tango vault's class-note
localai-workflow class-note --dry-run --limit 5
```

**A workflow is a skill that lives in the vault it acts on** —
`<vault>/.localai/skills/<name>/SKILL.md` with `dispatch.workflow: true`.
LocalAI supplies the queue, the grouping, the LLM call and the git
discipline; the vault supplies what to write and where. That split is what
keeps a vault self-contained: clone it and its operations come with it.
LocalAI never reimplements `bin/acquire.py`; it invokes it.

Vault skills live in their own table keyed by `(vault, name)`. Two vaults
may both define `class-note` — they are different operations and neither
shadows the other or the global set — and `registry.get(name)` never falls
back from a vault to global, because silently running the wrong one is
worse than not finding it. They never enter the voice trigger table: a
workflow is chosen for a destination, not spoken, which is also why it may
declare no `triggers`.

**Triage** runs the two-stage classifier from
[`docs/routing-eval.md`](docs/routing-eval.md) and records `gate` and
`vault` on the item. `none` is stored as a real answer — an absent field
would make "no vault covers this" indistinguishable from "not looked at
yet". A memo the gate drops is still kept and still routed: `noise` means
*do not propose this*, never *delete this*. Nothing in the system deletes
an inbox item except a human clicking Delete.

**Grouping is the part the corpus forced.** Recording after a tango class
produces a burst — five memos inside ten minutes on 2023-10-13, each a
separate point from one lesson. The unit is the class, not the recording,
so `group_by_session` runs memos together when they are within 90 minutes
of each other, and two sessions on one day stay separate rather than
merging.

The timestamp that grouping turns on is **the filename**, not the mtime.
`meta.source_mtime` is when iCloud materialised the file, so 19 recordings
spanning two years all carry the day they happened to sync — `vmtranscribe`
documents this and sorts by filename for the same reason. Getting this
wrong produced one "class" of 19 memos before it was caught.

**Placeholders** in a workflow body: `{date}`, `{when}` (full recording
timestamp), `{id}` (its digits), `{memos}`, and `{vaults}`, substituted by
`render_prompt`. An unknown one is left visible rather than expanded to
empty — a prompt that still says `{teacher}` is debuggable, one that
silently says nothing is not. `{date}` was missing once and the model,
left to infer a format, produced `13.10.2023` for twelve notes and
`2024-01-24` for two.

**`group:`** decides how many items one run consumes — `session` (memos
recorded close together: one class, one evening), `item` (one at a time;
an idea is standalone, and two recorded minutes apart are two ideas), or
`all` (the whole set, for a workflow whose question is about the corpus).

**`path:`** may use `{date}`, `{id}` and `{slug}`, where the slug comes
from the generated note's own title — so a vault whose files are named
`20251211175143-indieauth-specification.md` gets notes that match, rather
than the vault bending to the tool. A note with no title is a failure, not
a file called `note.md`. And a re-run reuses the path recorded in the
stage record rather than re-deriving it: a slightly different title would
otherwise write a new file and orphan the old one.

**`reject:`** in a workflow's dispatch is negative space on the generated
output: a list of regexes that must not match. Enumerating what must not
appear is far cheaper than specifying what must, and it is mechanically
checkable. `class-note` rejects Cyrillic, because Qwen drifts out of
Polish about once in fourteen long generations and a note nobody reads
for a month is exactly where that goes unnoticed. A trip retries once —
the failure is stochastic, so the same prompt usually clears it — then
logs `rejected` and leaves the items unprocessed for a later pass rather
than writing a note it just judged bad.

### Proposals — what could be run, annotated on the item

`localai-workflow propose` asks **every** proposable workflow about
**every** item it could apply to, and records the answer — `yes` and `no`
both — as `item["proposals"][<workflow>]`.

Every workflow is asked rather than one classifier picking among them:
the answers are independent, an item may warrant two operations or none,
and a single `choice` would force exactly one. `no` is recorded as
deliberately as `yes`, or every pass re-asks what it has already answered.

**A proposal is an offer, never an action.** Nothing runs because one
exists. `run_workflow` then selects on *"was I proposed for this item"* —
which is why the vault stopped being the top-level concept: which vault a
*different* classifier routed an item to no longer decides what may even
be considered. `proposable()` filters on lane, source, gate and the loop
guard, deliberately **not** on vault.

`vault` and `gate` are still written by `triage` and still recorded. They
are a truthful record of what that classifier said; they are simply no
longer the selection key. The one place `vault` still selects is a
workflow with `propose: false` — one that is about a *set* rather than an
item (`propose-vault` asks what the whole homeless corpus is missing,
which no single memo can be asked) and so has no proposals to go on.

**The description is the classifier.** `class-note`'s first description
explained why the workflow groups rather than what an item looks like,
and it was proposed for 2 of 83 items. Rewritten as a criterion —
subjects, not rationale — it reached 10, and with the classifier's own
"no is the common answer" nudge removed, 15, every one agreeing with the
vault router. Same lesson as [`docs/routing-eval.md`](docs/routing-eval.md),
now on a second surface: a description is a routing prompt, not
documentation.

`proposal_version` therefore hashes **the description and the system
prompt around it** — not the workflow body, because what an operation
does when it runs does not change whether it applies. Leaving the system
prompt out was a real bug: editing the classifier's instructions
re-selected nothing, so every stale answer stayed and looked current.

### What a workflow operates on, and why nothing runs itself

A workflow declares its input under `dispatch.select`:

```yaml
select:
  vault: none | any | <name>   # default: the owning vault
  source: memo | any           # default: memo
  gate: keep | any             # default: keep
group: session | all           # default: session
output: vault | inbox | outbox
```

`vault: none` is what makes the majority of a corpus reachable at all —
most items route nowhere, and before this nothing could touch them. A
workflow with no owning vault is **global** (`~/.localai/skills/`), and it
cannot write notes: with no vault there is nowhere to put one, so it must
declare `output: outbox` (see *Outboxes*) or `output: inbox`, where its
result is a *proposal*, landing in `triage` with `source: agent` and
`derived_from` naming the items it came from.

**One rule is not declarable.** A workflow whose output is the inbox may
never consume an `agent` item — its own kind of output. Otherwise a
proposer reads inbox items, writes an inbox item, reads that, and runs for
ever. It lives in `workflows.selectable`, not in config, because a
configurable loop guard is a footgun with a switch on it.

**The guard stops a cascade, not the cost of the first pass**, which is
why generation still needs a person to start it. The line worth holding:

- **Annotation may auto-run.** `triage` sets `vault` and `gate`, creates
  nothing, and converges — each item is annotated once.
- **Generation may not.** It creates something every time it runs, so a
  human click is what bounds it. Stage records make a re-run idempotent
  per `(item, prompt_version)`; they do not make a *cascade* impossible,
  and only the click does.

### Taking an offer — the click

`POST /workflows/run {item_id, workflow}` queues a run and returns at
once; the `/inbox` offer chip grows a **Run** button beside it. Before
this the offers were visible and taking one meant retyping the name into
a terminal.

**The proposal is the authorisation.** The endpoint refuses anything the
item was not proposed for — a declined proposal (`proposed: false`) is a
recorded *no*, not a missing answer, and is refused too. Without that
rule the offers are decoration and any workflow can run on anything,
which is the shape the design moved away from when the vault stopped
deciding what may be considered.

**It runs the group, not the item.** `only_item` narrows a pass to the
one group its item belongs to and never widens one, because `group:` is
what the workflow declares it operates on: clicking one memo from a tango
class produces the note for the class, not a note about five minutes of
it.

**Nothing is durable, deliberately** ([`runs.py`](src/localai/runs.py)).
The registry lives in the server process and dies with it. That is not a
gap waiting for a lease — it is what removes the need for one. The
durable record of a run is the item's `stages` entry, written when the
run finishes; a server that dies mid-run leaves an item with no stage
record, which reads as *"this has not been done"*, which is true.
Nothing is stuck and nothing needs reclaiming.

The alternative — moving items into the `running` lane — would leave a
crashed run's memos outside the library for ever. That is the same
mistake as marking a consumed memo `done`, one layer down: a transient
position in the machine eating a piece of a durable library.

Three outcomes, and the middle one matters: `ok`, `nothing`, `failed`.
Writing nothing is **not** a failure — a reject pattern tripping, or a
note already on disk, is the system working, and a red mark there would
be a red mark on the one outcome `reject:` exists to produce.

**One worker, process-wide.** Clicking four offers queues four runs
rather than opening four 32B generations against one inference server. A
second click while a run is in flight joins it rather than starting a
rival — two runs racing to write one path is a wasted pass and a
confusing failure. Proper admission control across the foreground
(spoken, concurrent, bounded by `MAX_CONCURRENT_COMMANDS`) and
background classes is still a separate job.

**An offer is open until it has been run at the current prompt.** Not
until a stage record exists — `prompt_version` is derived from the skill
body, so editing a prompt re-opens exactly the items it affects, and that
is what the CLI selects on. The first version of the button ignored this
and the two surfaces disagreed about what was outstanding: 22 memos
carried a `class-note` written before stages existed
(`prompt_version: "unknown"`), 15 of them still proposed, and the page
showed every one as done. `GET /workflows/catalog` reports each
workflow's current version so the page can apply the same rule; the chip
then reads `Re-run`.

The rule is now written twice — `stage_is_current` in Python, `openOffers`
in the page — which is the thing to watch when either changes.

**The chip is the button.** Burying the only way to take an offer behind
a row expand made a feature that exists invisible; in the dense library
table the blue chip is clickable, and the detail view keeps a labelled
button. An offer nobody can find is not an offer.

**Elapsed time is shown while a run is in flight.** A class note took
11m44s and the chip said only `running…`, which is indistinguishable from
a freeze — and got reported as one.

### `append:` — what the vault wants in the note but must not pay to write

A class note ends with the raw transcript. Having the model emit it cost
**10 of that run's 11m44s**: 3741 output tokens at 5.3 tok/s, of which
841 characters were the note and 10,552 were the transcript retyped.

Worse than slow, it was *wrong*. The copy came back different from the
source — the model quietly dropped part of the tail — and that section
exists precisely because it is the only faithful record of what was said.
And at `max_tokens: 4000` a longer memo would have truncated it silently.

So a workflow declares the text under `dispatch.append`, a template
rendered with the same placeholders as the prompt and appended after
generation. The vault still owns the format; code does the copying. The
same idea-note run went from 152s to **52s**, and the transcript is now
byte-identical to its source.

Appended *after* the reject check, deliberately: `reject:` is a judgement
on what the model produced, and running it over the source transcript
would refuse a good note for its input.

A result that hits the 4000-token limit on the local backend is recorded
as `failed` and not written: a note missing its end looks finished to
whoever reads it. The `haiku` route only logs its stop reason.

### Running a workflow the classifier declined

`workflows.manual` in `config.yaml` names the workflows a person may
start on any item, past the proposal. It exists because a classifier is
wrong in both directions, and a wrong `no` made an item *unreachable*
once the endpoint began refusing what was not proposed — `20260903
121226` opens with the word *Pomysł* and `idea-note` declined it.

It relaxes the proposal and nothing else. Selection falls back to
`proposable`, which still enforces the lane, the workflow's declared
source and gate, and the loop guard that stops a proposer consuming its
own output — that one is in code, not config, for the same reason as
before. The stage record says `run by hand; not proposed for this item`,
because "a person overruled the classifier" is a different fact from "the
classifier agreed", and the difference is what tells you a description
needs work.

The UI keeps them apart: an offer is a blue chip in the row, `run anyway`
is a quiet row in the detail view. Overruling a classifier should not
look like taking up its suggestion.

### A built-in voice skill, run on an inbox item

`key-points`, `next-action` and `name-concept` are in `workflows.manual`
and run on a memo, with **the same prompt as the voice path** — four
lines of dispatch each and not one word of the body changed. The
alternative was a second copy of the prompt written around `{memos}`, and
`key-points` is forty lines of tuned rules: two copies is one of them
quietly getting worse.

Three things make one prompt serve both entry points:

- **`item_as:`** names which of the skill's own input slots the item
  fills, and it genuinely differs per skill: `key-points` reads its
  material from `{clipboard}` and treats `{transcript}` as the command
  that asked for it, while `name-concept` reads the description straight
  out of `{transcript}`. One guessed mapping would put the memo in the
  wrong slot for one of them. Everything else the skill declares under
  `inputs` is emptied — those are *known* placeholders with no value
  here, which is not the same as an unknown one, and leaving them alone
  sends the model the literal text `{clipboard}`.
- **The sink is derived.** A built-in declares `clipboard+notification`,
  and neither exists on this path: there is no clipboard to write to and
  nobody to notify. A workflow run has two sinks and with no vault only
  one is left, so it writes to the inbox.
- **`lane:`**, defaulting to `triage`. `propose-vault` produces an open
  decision, which is what that lane is for; `key-points` produces durable
  output nobody has to act on, which is `library`. Putting the second in
  `triage` would rebuild the exact bug the lanes split fixed.

They declare `propose: false`. "Could key points apply to this memo" is
yes for nearly all of them, so asking a classifier per item would buy
noise at one model call each — being in `workflows.manual` is the whole
mechanism.

**`backend:` is a route, not always a model id.** "haiku" means
Anthropic's cloud API, "gemma" the small local model; anything else is a
literal model id. `_llm` read it as a model id, so the first run of a
built-in as a workflow sent the string `haiku` to oMLX and got a 404,
and the stage record would have said `model: haiku`. `model_for()` now
resolves the route, and both use it. Worth knowing what it means: these
three send the memo transcript to Anthropic, which is a different data
class from the clipboard snippets the voice path sends.

Measured on one 10,000-character memo: 8.2s, 11.8s, 17.9s — against
152-704s for the local 32B workflows.

The one gap worth naming: a crash *between* the vault write and the stage
record leaves a note no item claims, and a re-run would derive a fresh
slug rather than overwrite it. That window exists for the CLI too.

### Scheduled — annotation runs itself, generation does not

`triage` and `propose` are stages four and five of `vmpipeline.sh`, on
the same fifteen-minute timer as fetch, transcribe and ingest. A memo
recorded on a walk is already carrying its vault and its offers by the
time anyone opens the inbox.

They may run unattended because of the invariant above: they are
annotation. They create nothing, and each converges — an item is
classified once and then skipped. The generative workflows are not
scheduled and will not be.

Two stages rather than one, because neither needs the other to have
succeeded: an item `triage` has not reached yet carries no `gate`, so it
is simply not proposable, and it waits for the next fire rather than
blocking anything.

**A quiet pass writes nothing and costs 0.33s** — no network, no log
line. That is the contract `localai-ingest` already held, and it is what
makes the log worth reading: anything in there happened. Three things
were in the way of it, and all three are the same mistake in different
places — routine output that only looks harmless until it repeats 96
times a day:

- The skill registry announced its inventory in plain text on stderr.
  Plain text is what vmpipeline's tagger wraps as `level: error`, so
  "loaded 21 active skills" would have shown as a fault on `/status` for
  ever. `skills.set_reporter()` now lets an entry point choose the shape
  *and* the volume: `_log` is inventory and a scheduled pass drops it,
  `_warn` is a parse error or a missing permission and nothing drops
  that.
- Both passes logged their count unconditionally, including `count: 0`.
- **A sleeping inference backend used to be a pipeline failure.** It
  exits 0 now, with a `backend_unreachable` error line. The distinction
  matters because a non-zero stage sets the whole pass's exit code, and
  `/status` reads that as the voice-memo pipeline being broken — when in
  fact the memos were fetched, transcribed and ingested, and only their
  annotation is late. The error line still reaches `/status`'s problem
  list, which is the surface that describes it correctly. Whatever was
  classified before the failure is kept: both passes write per item.

**The store gained a second writer process here.** `inbox.py` used to
document itself as single-writer — the server alone touching the file —
and `localai-workflow` had already quietly made that false; scheduling
it turns an occasional hand-run into a writer firing alongside the
server every fifteen minutes. Appends now take an exclusive `flock` and
reads a shared one. Said plainly: **no failure was observed without it.**
Eight processes writing 70KB records concurrently produced no torn line,
because a single `write()` to a regular file opened `O_APPEND` is atomic
here. The lock is the difference between safety that is stated and
safety that happens to hold.

### The edges, and what a run cost

Both ends of the edge were already stored, and **neither was ever read**:
`stages[<workflow>].output` is `inbox:<id>` or `<vault>:<path>`, and
`derived_from` on the produced item names what it came from. Written and
discarded is how a link stops existing in practice — a `key-points`
result sat in the library with no way back to the memo it read.

The inbox now renders both. A forward link to an inbox item is
navigable; `<vault>:<path>` is shown as text, because a browser cannot
open a file and pretending otherwise is worse than plain code. Jumping
clears whatever is hiding the target — a derived item usually sits in a
different lane from its source, and an active search or skill filter
excludes it — otherwise the click looks broken.

**`seconds` and `chars` are now on the stage record.** The run registry
knows both and dies with the server process, and the spread is the main
thing worth knowing about a generative workflow: 7.7s for `key-points`
on haiku against 704s for `class-note` on the local 32B. Recorded on
every terminal outcome including `rejected`, because a reject that took
twelve minutes is worth seeing.

### What has already been done to an item

**Three questions, three fields.** `lane` is where an item sits, `read` is
whether you have looked at it, and `stages` is what has been *done* to it.
Collapsing the third into the first was a real bug: marking a memo `done`
because a workflow consumed it pulled 22 memos out of the searchable
library. A memo that became a class note is still a memo. Items stay in
`library` for ever; only `stages` changes.

A `stage` op folds into `item["stages"][<name>]`:

```json
{"stage": "class-note", "status": "ok", "prompt_version": "6c09b626",
 "model": "Qwen2.5-32B-Instruct-4bit", "run": "…",
 "output": "tango:class/2023-10-13.md", "ts": "…"}
```

Failures are recorded too, and deliberately: *"class-note tried this and
refused it"* is a different state from *"class-note has not looked at
this"*, and only the first says a prompt needs work. Re-running replaces
the folded entry while every attempt stays in the journal behind it.
`/status` aggregates it as `stages: {class-note: {ok: 22}}`, and a
`rejected` or `failed` anywhere sets `needs_attention` — nothing else in
the system would ever mention it.

**`prompt_version` is derived, never declared** — sha256 of the skill
body, first 8 hex. A hand-maintained version goes stale the first time
someone edits a prompt and forgets to bump it, and a stale version is
worse than none because it asserts that old output is current.

That makes selection automatic: a workflow runs on items whose recorded
version for it differs from the current one. **Edit a prompt and the
affected items re-select on their own.** `--redo` is only needed to re-run
at the *same* prompt. Overwrite is likewise derived — a group is
overwritten only where this workflow already produced something for it, so
a fresh group can never clobber a note that arrived another way.

Items processed before stages existed carry `prompt_version: "unknown"`,
which differs from any real version, so they re-select on the next pass.
That is the truthful record rather than a convenient one.

### Writing into a vault

[`vault.py`](src/localai/vault.py). The rule is narrower than "refuse on a
dirty tree", which is both too strict and beside the point — an Obsidian
vault has a person editing in it. What actually goes wrong is sweeping
someone's uncommitted work into a commit attributed to a run, so that
reverting the run reverts them too. So:

- **Commit only the paths the run wrote** (`git commit --only -- <path>`).
  Staged work elsewhere is untouched and unmentioned.
- **Refuse only when the target itself is dirty.**
- Refuse rather than clobber an existing note; identical content is a
  no-op, not a failure.
- Temp-then-rename, so Obsidian never sees a partial note.
- A vault without git still gets the write and is *reported* as having no
  undo — which is what makes such a write a pivot needing a gate rather
  than a veto window. Deciding is the caller's job.

## Ingest — `localai-ingest`

Takes finished voice-memo transcripts from `~/VoiceMemoTranscripts` into
the inbox `library` lane. [`ingest.py`](src/localai/ingest.py) is
deliberately the same shape as the two upstream stages it follows:
`flock` on its own ledger (an overlapping fire is a no-op), ledger entry
only after the POST lands, filename order rather than mtime, and a
backlog cap that logs what it deferred instead of truncating silently.

```bash
localai-ingest                    # one pass over whatever is new
localai-ingest --dry-run          # say what it would do, touch nothing
localai-ingest --max-files 200    # backfill; the default cap is 50
```

Reconciliation by scan, not a watcher — the scan treats "already
present" and "just arrived" identically, so the backlog sitting on disk
is ingested by the same code path as tomorrow's arrivals, with no
separate backfill mode and nothing missed while nothing was running.

It is the third stage of `vmpipeline.sh` (it emits one JSON object per
line on stderr and keeps stdout empty, which is what that script's tagger
expects), followed by `triage` and `propose` — see *Scheduled* above.

**Identity.** `POST /inbox/ingest` hashes the transcript text
(sha256, stripped, not normalised) and refuses a second copy of content
it already holds. The ledger is the fast path; the hash is the one that
cannot drift, so a lost ledger replays harmlessly. It also collapses
genuine duplicates — the initial backfill of 119 transcripts produced
110 items, the nine collisions all being Whisper hallucinating the same
text on silence.

The hash is what later stages key their output on
`(content_hash, stage, prompt_version, model_id)`, so a changed prompt
can be re-run over history without redoing transcription — which stays
keyed on its own source file and is never touched again.

## Inbox UI

Menu bar → **Open Inbox**, or `http://127.0.0.1:8765/inbox`.

Durable output for background skills (`output: inbox` — currently
`en-flashcard`, `explain-snippet`, `fact-check`, `save-quote`,
`save-place`): copy a snippet while reading, say the command, keep
reading; results wait here. Backed by
`~/.local/share/localai/data/inbox.jsonl` (append-only journal, server
is the only writer — menu app POSTs `/inbox/add`).

**Lanes, and why there are two fields.** An item carries a `lane` (where
it sits in the machine) and a `read` flag (whether you have looked at
it). The pre-lane `status` field answered both at once, which made a
library of finished, durable skill output indistinguishable from a
backlog of things waiting on someone — 41 items reading as "pending"
when every one of them was simply output nobody had needed to act on.
Only `lane` carries urgency. The vocabulary is fixed in
`inbox.VALID_LANES`: `library` (durable output, terminal, unbounded),
`triage` (an open decision, bounded and counted), `running`, `review`,
`done`, `failed`, `lapsed`. Today only `library` is written; the run
lanes are defined ahead of use because ops carrying a lane are permanent
in an append-only journal, so *renaming* one later means migrating
history.

Items written before lanes existed carry only `status` and are derived
on read (`inbox._with_lane`): every legacy status maps to `library`,
`done`/`archived` map to read. Nothing was migrated — no transition ever
happened, so writing one would record an event that did not occur.

- Tabs are lanes, rendered from whichever lanes hold items (`library` and
  `triage` always). Tab counts are *unread*, not total. Per-skill filter
  plus a search box spanning skill, response, transcript, snippet and the
  ingest metadata; polls every 5s.
- The `library` lane renders as a **dense table** — one line per item,
  click to expand — because the library is searched, not swept: you
  arrive with a question. Every other lane keeps the card list, because
  those hold decisions and a decision needs its content visible without a
  click. That split is what lets 110 ingested memos land without making
  the surface worse.
- Dates shown are when the item *happened* (`meta.source_mtime` for an
  ingested memo), not when it was added — a backfill stamps 110 items
  with the same ingest minute, which tells you nothing.
- The dot toggles read/unread. One glyph of provenance per row: `✱` skill,
  `◉` ingested, `▷` proposed by an agent.
- Responses that parse as JSON `[{front, back, example?}]` render as
  flashcard rows; "Export Anki TSV (N)" downloads every not-yet-exported
  flashcard (regardless of tab/skill filter; explanations etc. never
  export) and stamps those items `exported` so the next export only
  picks up new cards. "incl. exported" rebuilds the full deck instead.
  "Edit" on a flashcard item makes the cells editable in place (Save
  clears the exported stamp so the fix re-exports; emptying front+back
  drops the card).
- Everything else renders as plain text — new inbox skills need zero UI
  changes.

## Troubleshooting

**"LocalAI is already running"** when running manually — the launchd-managed
instance owns the lock. Either kickstart that one or `launchctl bootout`
first (see Development workflow).

**Menu bar icon doesn't appear** — macOS hides status items when the bar is
crowded. Cmd+drag any icon to expose hidden ones, or install Ice/Hidden Bar.
The icon IS being created (check `[icon]` lines in `/tmp/localai-app.log`).

**Wake word never fires** — check `[wake]` score lines in the log. If max
scores cluster below `wake.threshold`, lower it in
`~/.config/localai/config.yaml`. If there are no score lines at all, the
mic isn't producing audio (System Settings → Sound → Input).

**`heard_voice=False` despite speaking** — Silero VAD silently fails on
some mic profiles. The RMS fallback (`_COMMAND_RMS_FLOOR=0.01`) usually
catches it. Inspect `vad[…] rms[…] audio_peak=…` in the finalize log line
to diagnose.

**Wake word dead / `{selection}` falls back to clipboard after changing
the agents' binary** — TCC permissions are per code identity. Both
agents run `.venv/LocalAI.app` (built by `scripts/make-scoped-python.sh`
from `install.sh`): a minimal bundle around the framework interpreter's
final image, re-signed as `com.localai.agent`, with an Info.plist
carrying `NSMicrophoneUsageDescription`. Privacy & Security should show
a single **LocalAI** entry under Microphone (prompted automatically on
first mic use) and under Accessibility (register it via menu bar →
**Enable Selection Access…**, then flip the toggle and kickstart both
agents). Don't try adding `.venv/bin/python` by hand: the picker can't
enter hidden `.venv`, TCC matches the resolved global framework python,
a plain copy shares the original's cdhash, and the `bin/python3.x` stub
exec()s the global Python.app anyway — the bundle + custom-identifier
re-sign is what makes the identity unique. After `brew upgrade python`
re-run `scripts/install.sh` (rebuilds the bundle; new cdhash ⇒ macOS
drops the toggles — re-enable them). Without the grants: no mic = no
wake word at all; no Accessibility = selection degrades to clipboard.

**Server not reachable from menu app** — menu app starts before server is
ready, status sticks at "server unreachable". Easy fix:

```bash
launchctl kickstart -k gui/$(id -u)/com.localai.menubar
```
