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

## Install / uninstall

```bash
scripts/install.sh      # writes plist, bootstraps + kickstarts agent
scripts/uninstall.sh    # bootouts + removes plist
```

`install.sh` is idempotent — re-run it after pulling new code or editing
config to pick up changes.

## Restart commands

After a code change to anything inside `src/localai/`:

| What changed                         | Restart                                                    |
|--------------------------------------|------------------------------------------------------------|
| `app.py`, `wake_listener.py`, `pipeline.py`, `cli_dispatch.py`, `intent_prompts.py`, `datalog.py` | menu bar |
| `server.py`, `registers_ui.py`, `composer.py`, `inbox.py`, `inbox_ui.py`, `intent_prompts.py`, anything imported by the server | server |
| `intent_prompts.py`, `registers.py`, `selection.py` (used by both) | both                          |
| `clients/streamdeck/src/*`             | `cd clients/streamdeck && npm run pack && open com.localai.registers.streamDeckPlugin` (reinstalls the deck plugin) |
| `~/.config/localai/config.yaml`      | both                                                       |

Commands:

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

## Logs

| File                              | What's there |
|-----------------------------------|--------------|
| `/tmp/localai-app.log`            | menu-bar app stdout+stderr (wake events, icon state, timing, tracebacks) |
| `/tmp/localai-server.err.log`     | server stderr (timing, intent classifications, dispatch results) |
| `/tmp/localai-server.out.log`     | server stdout (uvicorn access logs) |
| `/tmp/localai-dispatch.log`       | per-action dispatcher trace (osascript calls, results) |
| `~/.omlx/logs/server.log`         | oMLX server log |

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

## Inbox UI

Menu bar → **Open Inbox**, or `http://127.0.0.1:8765/inbox`.

Review queue for background skills (`output: inbox` — currently
`en-flashcard`, `explain-snippet`, `fact-check`): copy a snippet while
reading, say the command, keep reading; results wait here. Backed by
`~/.local/share/localai/data/inbox.jsonl` (append-only journal, server
is the only writer — menu app POSTs `/inbox/add`).

- Tabs New / Done / Archived / All + per-skill filter; polls every 5s.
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
