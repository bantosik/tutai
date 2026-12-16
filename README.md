# Tutai

Dictation, voice commands and small AI tools for macOS, running mostly on
your own machine.

- **Dictate anywhere.** Hold a key, talk, let go: the text appears at the cursor.
- **Run commands by voice.** Say "hey Jarvis", then for example "open Safari",
  "fix grammar" or "translate this". Commands that work on text read it from
  the clipboard and put the result back there.
- **Script it.** Command-line tools for transcription, text recognition in
  images, speech, and prompts to a local language model.

Needs an Apple Silicon Mac with 16 GB of RAM or more.

**Language.** Speech recognition detects the language you speak. The built-in
skills were written for a Polish speaker: their prompts are in Polish, most
have both Polish and English trigger phrases, and some always answer in Polish
(`summarize-clipboard`, for example). To change one, copy its folder from
`src/tutai/skills_builtin/` to `~/.tutai/skills/` and edit the prompt.

## What leaves your Mac

Speech recognition, speech output and the local language models run on your
machine. These parts use the network:

- **Seven built-in skills send text to Anthropic's API**: `ask`,
  `assumptions`, `key-points`, `name-concept`, `next-action`, `reply` and
  `steelman`. They send what you said and, for most of them, your clipboard.
  They work only if you add an Anthropic API key; without one they fail and
  everything else keeps working.
- Voice web searches open DuckDuckGo in your browser, and `youtube-subs`
  contacts YouTube.
- Models are downloaded from Hugging Face and GitHub the first time they are
  needed.

To run one of those seven skills locally, copy it to `~/.tutai/skills/` and
change `backend: haiku` to `backend: default`.

---

## Table of contents

- [Quick start](#quick-start)
- [Memory profiles](#memory-profiles)
- [Using the menu-bar app](#using-the-menu-bar-app)
- [CLI commands](#cli-commands)
- [Models](#models)
- [Apple Shortcuts integration](#apple-shortcuts-integration)
- [Permissions](#permissions)
- [Configuration](#configuration)
- [How it fits together](#how-it-fits-together)
- [License](#license)

---

## Quick start

These steps take a fresh Apple Silicon Mac to a working install with the
**small** memory profile (16 GB RAM is enough). For the big machine, see
[Memory profiles](#memory-profiles).

```bash
# 0. Prerequisites: Homebrew, then Python 3.13, uv and ffmpeg (mlx-whisper
#    shells out to ffmpeg to decode audio)
brew install python@3.13 uv ffmpeg

# 1. The LLM server: oMLX (separate service, not part of this repo)
brew tap jundot/omlx https://github.com/jundot/omlx
brew install jundot/omlx/omlx
# The small profile needs exactly one model (~4 GB). `hf` comes with
# huggingface_hub: `uv tool install huggingface_hub` if you don't have it.
hf download mlx-community/gemma-4-e4b-it-4bit \
  --local-dir ~/.omlx/models/gemma-4-e4b-it-4bit
# Tutai and `make doctor` expect oMLX on port 5555. Run it once in the
# foreground to persist that to ~/.omlx/settings.json, Ctrl-C, then start
# the background service:
omlx serve --model-dir ~/.omlx/models --port 5555
omlx start

# 2. Tutai itself (creates .venv; installs mlx-whisper, not llama.cpp)
git clone <this repo> ~/projects/tutai && cd ~/projects/tutai
make install

# 3. Config. The example uses the `small` profile (see Memory profiles
#    below if your Mac has 36 GB or more). Skim it once: pick a TTS voice,
#    and optionally add vaults (notes folders Tutai may write into) and
#    outboxes (folders it drops finished files into).
mkdir -p ~/.config/tutai
cp config.example.yaml ~/.config/tutai/config.yaml

# 4. Fetch the TTS voice your config names (~64 MB) and report on the rest
make models

# 5. Verify: models, oMLX, memory profile vs. this Mac's RAM, permissions
make doctor

# 6. Try it
.venv/bin/tutai-transcribe path/to/audio.m4a
make run          # menu-bar app (needs Accessibility + Microphone)
```

To run it permanently, `scripts/install.sh` installs both LaunchAgents
(server and menu bar) and starts them.

For keyboard and mouse shortcuts (hold right ⌘ to dictate, a Caps Lock
layer), see [`clients/karabiner/`](clients/karabiner/README.md).

Optional: to use the skills that call Anthropic's API, store a key in the
Keychain (the command asks for it), then restart the server:

```bash
security add-generic-password -a "$(id -un)" -s ANTHROPIC_API_KEY -w
```

```bash
launchctl kickstart -k gui/$(id -u)/com.tutai.server
```

---

## Memory profiles

Tutai keeps several models in memory at once: a speech-to-text model
(Whisper), one or two language models served by oMLX, and optionally a
model that matches spoken app names. How many of them fit depends on your
Mac's RAM, so the config has a single line that picks a set sized for it:

```yaml
profile: small    # or: large
```

**Which one do I need?** Check your RAM under Apple menu → About This Mac
(or run `sysctl -n hw.memsize`, which prints bytes).

- **16–32 GB → `small`.** This is what `config.example.yaml` ships with, so
  if you followed the quick start you already have it.
- **36 GB or more → `large`,** if you want the bigger language model's
  better answers. You also need to download it (below).

`make doctor` tells you if your profile wants more RAM than the Mac has.

| | `small` | `large` |
|---|---|---|
| RAM it is sized for | 16 GB | 36 GB or more |
| Main language model, used for voice commands, workflows and skills without their own model | Gemma 4B (`gemma-4-e4b-it-4bit`, ~4 GB) | Qwen 2.5 32B (`Qwen2.5-32B-Instruct-4bit`, ~18 GB) |
| Fast language model, used for quick classification and short rewrites | the same Gemma, so only one model is loaded | Gemma 4B (~4 GB) |
| "Open app" matcher (bge-m3, 2.3 GB): picks the right app from a spoken name | off — the language model picks the app | on |
| Speech-to-text | Whisper large-v3-turbo (~1.6 GB) | same |
| Loaded when the server starts (the rest loads on first use) | Whisper | Whisper and the app matcher |
| Memory in use, roughly | ~7 GB | ~27 GB |

**What you give up on `small`.** Everything works on both profiles. Skills
that use the cloud (`backend: haiku` in their SKILL.md, e.g. ask, key-points,
reply) and skills already written for the small model (`backend: gemma`,
e.g. translate, rephrase) behave identically. Everything else that uses the
main language model — voice commands that need real reasoning, workflows,
and local-only skills such as clean-message — runs on Gemma 4B instead of a
32B model, so expect rougher output there. Spoken app names are matched a
little less reliably.

**Switching to `large`.** Set `profile: large` in
`~/.config/tutai/config.yaml`, download the bigger model into oMLX, and
restart oMLX and Tutai:

```bash
# the 32B language model, into oMLX's model folder (~18 GB)
hf download mlx-community/Qwen2.5-32B-Instruct-4bit \
  --local-dir ~/.omlx/models/Qwen2.5-32B-Instruct-4bit
# the app matcher, into the Hugging Face cache (~2.3 GB)
hf download BAAI/bge-m3 --include "onnx/*"
```

If the app matcher is missing, Tutai does not fail: the language model
picks the app instead, as on `small`.

**Changing one thing.** A profile only supplies defaults. Any value you set
yourself in config.yaml wins, so you can keep a profile and swap a single
model. For example, to squeeze into an **8 GB** Mac:

```yaml
profile: small
models:
  whisper_model: "mlx-community/whisper-small-mlx"   # ~0.5 GB; less accurate, especially for Polish
server:
  preload: []                                       # load nothing until it is first used
```

Keep the `profile:` line. Without it nothing is preset and you would have to
set every model yourself; a misspelt profile name stops Tutai with an
error that lists the valid ones.

oMLX also has its own memory limit (by default your RAM minus 8 GB) and
unloads the least recently used model when it runs low; see its README for
`--memory-guard`.

**Optional components.** `make install` installs only what the profiles
above need. The older in-process language-model backend
(`llm_backend: "local"`, which runs a GGUF file through llama.cpp instead of
oMLX) is not installed by default; add it with `make install-llama`.

---

## Using the menu-bar app

`scripts/install.sh` starts it now and at every login. An icon in the menu bar
shows whether it is listening. There are two ways to talk to it.

**The wake word.** Say "hey Jarvis", wait for the sound, then say the command.
It ends when you stop talking. The word is `wake.word` in the config.

**A key.** The app listens for two keys that no keyboard has, so they never
clash with anything: **F18** for dictation and **F19** for a command. A
remapper turns a real key or mouse button into one of them; the ready-made
[Karabiner rules](clients/karabiner/README.md) use right ⌘ for dictation.
Hold it while you talk, or tap once to start and again to stop.

| Say | What happens |
|---|---|
| "open Safari" | opens the app |
| "start dictation", then talk | your words go to the clipboard (with the dictation key, they are also pasted at the cursor) |
| "note this", then talk | saves a note in Apple Notes |
| "fix grammar", "rephrase this", "translate this" | reworks the text on the clipboard |
| "flashcard", "explain this", "fact check" | works in the background; the result waits in the inbox |

The inbox is at <http://127.0.0.1:8765/inbox>, or **Open Inbox** in the menu.
**Pause Listening** turns the wake word off; the keys still work.

Each command is a *skill*, a folder with a prompt in it. The built-in ones are
in [`src/tutai/skills_builtin/`](src/tutai/skills_builtin/); put your own in
`~/.tutai/skills/`. [CONTRIBUTING.md](CONTRIBUTING.md#adding-a-skill) has a
complete example.

---

## CLI commands

The commands are in `.venv/bin/`. All are **pipeable**: stdout contains only the result; progress goes to stderr (silence with `2>/dev/null`).

Each call loads the models it needs. If the Tutai server is running, `export TUTAI_SERVER=http://127.0.0.1:8765` makes plain-text transcription and prompts use the models it already has in memory, which is much faster.

Besides the two below there are `tutai-ocr` (text in an image), `tutai-tts` (speak text) and `tutai-doctor` (check the setup); each has `--help`.

### `tutai-transcribe`

Transcribe an audio or video file with the Whisper model from your config. Accepts common formats (`.opus`, `.m4a`, `.mp3`, `.wav`, `.flac`, `.mp4`, `.mov`, …).

```bash
tutai-transcribe AUDIO_FILE [--format text|json|srt]
                              [--language LANG]
                              [--model MODEL]
                              [--copy]
                              [--output FILE]
```

| Flag | Description |
|------|-------------|
| `--format text` | Plain transcript (default) |
| `--format json` | List of `{start, end, text}` segments |
| `--format srt` | SubRip subtitles (great for video) |
| `--language pl` | Force language (`en`, `pl`, `es`, …). Default: auto-detect. |
| `--model MODEL` | Use another Whisper model; see [Switching the Whisper model](#switching-the-whisper-model) for names |
| `--copy` | Also copy the result to the macOS clipboard |
| `--output FILE` | Write to a file instead of stdout |

**Examples:**

```bash
tutai-transcribe meeting.m4a                          # → transcript on stdout
tutai-transcribe video.mp4 --format srt --output sub.srt
tutai-transcribe interview.opus --language en --copy
```

### `tutai-llm`

Run a prompt through the configured local LLM. Accepts the prompt as an argument, from stdin, or both (concatenated).

```bash
tutai-llm [PROMPT] [--system "..."]
                     [--model MODEL]
                     [--stream]
                     [--copy]
                     [--max-tokens N]
                     [--temperature 0.0-1.0]
```

| Flag | Description |
|------|-------------|
| `--system, -s` | System prompt override (replaces config default) |
| `--model MODEL` | Use another model that oMLX serves, by name |
| `--stream` | Print tokens as they're generated |
| `--copy` | Copy the response to the clipboard |
| `--max-tokens` | Cap response length (default 512) |
| `--temperature` | Sampling temperature (default 0.7; use 0.1 for deterministic output) |

**Examples:**

```bash
# Direct prompt
tutai-llm "Explain TCP in one sentence."

# Stdin
echo "What is the capital of France?" | tutai-llm

# System-prompt override
tutai-llm --system "Always respond in pirate speak." "What is 2+2?"

# Strict JSON output
echo "Hi! Reminder: meeting tomorrow at 10am, bring Q1 numbers." \
  | tutai-llm --temperature 0.1 \
                --system 'Output JSON only: {"summary": string, "action_items": string[]}'
```

### Composing them

```bash
# Voice memo → summary in clipboard
tutai-transcribe memo.m4a 2>/dev/null \
  | tutai-llm --system "Summarize in 3 bullet points." --copy

# Audio → translation
tutai-transcribe audio.opus 2>/dev/null \
  | tutai-llm --temperature 0.1 \
                --system "You are a translator. Output ONLY the Polish translation. No explanation."

# Read a file, ask a question about it
cat notes.txt | tutai-llm "Summarize the above in one paragraph."
```

---

## Models

### Where each model comes from

| Model | Used for | How it gets here | Size |
|-------|----------|------------------|------|
| Piper voice (e.g. `en_US-amy-medium`) | speaking | `make models` downloads the voice your config names | ~64 MB |
| Whisper (`mlx-community/whisper-large-v3-turbo`) | speech recognition | downloaded on first use | ~1.6 GB |
| openWakeWord (`hey_jarvis`) | wake word | comes with the installed package | ~2 MB |
| Silero VAD | noticing that you stopped talking | downloaded on first use | ~2 MB |
| Gemma 4B, and Qwen 2.5 32B on `large` | understanding commands, rewriting text | you download them into oMLX | ~4 GB, ~18 GB |

`make doctor` checks all of them and prints the command to run when one is
missing.

### Adding a different LLM

Language models are served by oMLX, a separate program. It serves every folder
in `~/.omlx/models` that holds a model in MLX format:

```bash
hf download mlx-community/<model> --local-dir ~/.omlx/models/<model>
```

Restart oMLX, then name the folder in `~/.config/tutai/config.yaml`:

```yaml
models:
  llm_remote_model: "<model>"        # main model
  llm_intent_fast_model: "<model>"   # fast model for classification
```

### Adding a different TTS voice

Piper has 100+ voices in 30+ languages at [`rhasspy/piper-voices`](https://huggingface.co/rhasspy/piper-voices/tree/main).

To install Polish voice "Darkman" for example:

```bash
DEST=~/.local/share/tutai/models
curl -fL -o "$DEST/pl_PL-darkman-medium.onnx" \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/pl/pl_PL/darkman/medium/pl_PL-darkman-medium.onnx"
curl -fL -o "$DEST/pl_PL-darkman-medium.onnx.json" \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/pl/pl_PL/darkman/medium/pl_PL-darkman-medium.onnx.json"
```

Then in your config:

```yaml
models:
  tts_model: "~/.local/share/tutai/models/pl_PL-darkman-medium.onnx"
  tts_config: "~/.local/share/tutai/models/pl_PL-darkman-medium.onnx.json"
```

The URL pattern is:

```
https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/<lang>/<lang_LANG>/<voice>/<quality>/<lang_LANG>-<voice>-<quality>.onnx
```

### Switching the Whisper model

Set any MLX Whisper model from
[mlx-community](https://huggingface.co/mlx-community) in your config; it is
downloaded on first use:

```yaml
models:
  whisper_model: "mlx-community/whisper-small-mlx"   # ~0.5 GB instead of ~1.6 GB
  whisper_language: "en"                             # null = detect automatically
```

Smaller models are faster and use less memory, but make more mistakes,
especially outside English.

---

## Apple Shortcuts integration

The two CLI commands are designed for shell pipelines, which makes them easy to wire into Shortcuts via the **Run Shell Script** action.

The full path to each binary is `<tutai>/.venv/bin/tutai-transcribe`, where `<tutai>` is the absolute path to wherever you cloned this repo. Get it with `pwd` from the repo root, then substitute it into the snippets below — Shortcuts doesn't inherit your shell `PATH`, so absolute paths are required.

```
<tutai>/.venv/bin/tutai-transcribe
<tutai>/.venv/bin/tutai-llm
```

Always set:
- **Shell**: `/bin/zsh`
- **Pass input**: as **arguments**
- Append `2>/dev/null` if you don't want the loading-progress messages to leak into the next action.

### Shortcut 1 — Right-click any audio file in Finder, get a transcript

1. **Shortcuts → New Shortcut**, name it `Transcribe Audio`.
2. In the right-side **i** panel, enable **Use as Quick Action** → **Finder**, set **Receive** to *Audio Files / Movies*.
3. Add **Run Shell Script** action:
   ```bash
   <tutai>/.venv/bin/tutai-transcribe "$1" --copy 2>/dev/null
   ```
4. (Optional) Add **Show Notification** with text `Transcript copied`.

→ Now: right-click any audio in Finder → **Quick Actions** → **Transcribe Audio**.

### Shortcut 2 — Voice memo → summary in clipboard

1. New Shortcut: `Summarize Voice Memo`. Receive: *Audio Files*.
2. **Run Shell Script**:
   ```bash
   <tutai>/.venv/bin/tutai-transcribe "$1" 2>/dev/null \
     | <tutai>/.venv/bin/tutai-llm \
         --temperature 0.1 \
         --system "Summarize this voice memo in 2-3 sentences. Output only the summary." \
         --copy 2>/dev/null
   ```
3. Add **Show Notification**: `Summary copied`.

### Shortcut 3 — Transcribe and save next to original

```bash
INPUT="$1"
OUTPUT="${INPUT%.*}.txt"
<tutai>/.venv/bin/tutai-transcribe "$INPUT" --output "$OUTPUT" 2>/dev/null
echo "$OUTPUT"
```

The Shortcut's output is the new file's path, so you can chain it into **Show in Finder** or **Open File**.

### Shortcut 4 — Translate audio file to Polish

```bash
<tutai>/.venv/bin/tutai-transcribe "$1" 2>/dev/null \
  | <tutai>/.venv/bin/tutai-llm \
      --temperature 0.1 \
      --system "You are a translator. Output ONLY the Polish translation of the user's text. No explanation, no greeting." \
      2>/dev/null
```

The shortcut's output is plain text; pipe it into **Copy to Clipboard**, **Quick Look**, **Send Message**, etc.

### Tips

- Always use absolute paths to the binaries — Shortcuts doesn't inherit your shell PATH.
- `2>/dev/null` keeps stderr noise (model loading messages) from polluting the next action.
- The first call after a reboot is slow (cold model load). Subsequent calls are fast because macOS caches the model files in disk cache.

---

## Permissions

Grant both under System Settings → Privacy & Security. Each should list a
single **Tutai** entry.

| Permission | What it is for | How to grant it |
|------------|----------------|-----------------|
| **Microphone** | hearing you | macOS asks the first time |
| **Accessibility** | pasting dictated text, reading the selected text, and keeping the dictation key from reaching other apps | menu-bar icon → **Enable Selection Access…**, turn on the switch, then [restart both agents](#configuration) |

Without Accessibility, commands use the clipboard instead of the selection.
The command-line tools that only read files need neither.

After `brew upgrade python`, run `scripts/install.sh` again. macOS then treats
Tutai as a new app, so turn the switches back on and
[restart both agents](#configuration).

---

## Configuration

Tutai reads `~/.config/tutai/config.yaml`; set `TUTAI_CONFIG` to use another
file. [`config.example.yaml`](config.example.yaml) explains the main settings.
After a change, restart both agents:

```bash
launchctl kickstart -k gui/$(id -u)/com.tutai.server
```

```bash
launchctl kickstart -k gui/$(id -u)/com.tutai.menubar
```

`data_logging` is off by default. Turned on, it keeps your commands and their
audio on this Mac for later review.

To remove the menu-bar app, run `scripts/uninstall.sh`.

---

## How it fits together

Three programs run in the background:

- the **menu-bar app** listens for the wake word and keys, and records;
- the **Tutai server** (`127.0.0.1:8765`) does speech recognition, runs skills
  and serves the inbox page. It has no password, so keep it on that address;
- **oMLX** (`:5555`) runs the language models.

More detail: [voice commands step by step](docs/pipeline.md),
[registers, a clipboard with several slots](docs/registers.md),
[Stream Deck plugin](clients/streamdeck/README.md), and the
[developer guide](CLAUDE.md) for restarting, logs and troubleshooting.

---

## License

Tutai's own code is under the [MIT license](LICENSE). It depends on other
projects with their own terms. Two matter if you want to redistribute it or
use it commercially:

- **Piper** (`piper-tts`, speech output) is GPL-3.0-or-later. A packaged app
  that includes it must follow the GPL.
- **The openWakeWord models** (such as "hey Jarvis") are
  [CC BY-NC-SA 4.0](https://huggingface.co/davidscripka/openwakeword), which
  does not allow commercial use.

Piper voices, Whisper, Gemma and Qwen each have their own license; check the
page you download them from.
