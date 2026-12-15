# LocalAI

A fully-local AI control center for macOS. Speech-to-text, LLM chat, text-to-speech — all running on your machine, no cloud.

Provides three things:

1. **A menu-bar app** with global hotkeys for dictation (speech → focused text field) and a voice assistant (speech → LLM → TTS).
2. **Pipeable CLI commands** for transcription and LLM completion that fit naturally into shell pipelines and Apple Shortcuts.
3. **A Python library** if you want to build something custom on top.

---

## Table of contents

- [Quick start](#quick-start)
- [Memory profiles](#memory-profiles)
- [CLI commands](#cli-commands)
- [Menu-bar app](#menu-bar-app)
- [Architecture](#architecture)
- [Models](#models)
  - [What gets downloaded and from where](#what-gets-downloaded-and-from-where)
  - [Adding a different LLM](#adding-a-different-llm)
  - [Adding a different TTS voice](#adding-a-different-tts-voice)
  - [Switching the Whisper model](#switching-the-whisper-model)
- [Apple Shortcuts integration](#apple-shortcuts-integration)
- [Permissions](#permissions)
- [Configuration reference](#configuration-reference)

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
# LocalAI and `make doctor` expect oMLX on port 5555. Run it once in the
# foreground to persist that to ~/.omlx/settings.json, Ctrl-C, then start
# the background service:
omlx serve --model-dir ~/.omlx/models --port 5555
omlx start

# 2. LocalAI itself (creates .venv; installs mlx-whisper, not llama.cpp)
git clone <this repo> ~/projects/localai && cd ~/projects/localai
make install

# 3. Config. The example uses the `small` profile (see Memory profiles
#    below if your Mac has 36 GB or more). Skim it once: pick a TTS voice,
#    and optionally add vaults (notes folders LocalAI may write into) and
#    outboxes (folders it drops finished files into).
mkdir -p ~/.config/localai
cp config.example.yaml ~/.config/localai/config.yaml

# 4. Fetch the TTS voice your config names (~64 MB) and report on the rest
make models

# 5. Verify: models, oMLX, memory profile vs. this Mac's RAM, permissions
make doctor

# 6. Try it
.venv/bin/localai-transcribe path/to/audio.m4a
make run          # menu-bar app (needs Accessibility + Microphone)
```

To run it permanently, `scripts/install.sh` installs both LaunchAgents
(server and menu bar) and starts them.

For keyboard and mouse shortcuts (hold right ⌘ to dictate, a Caps Lock
layer), see [`clients/karabiner/`](clients/karabiner/README.md). The whole
setup of another Mac, in Polish, step by step:
[`docs/drugi-komputer.md`](docs/drugi-komputer.md).

---

## Memory profiles

LocalAI keeps several models in memory at once: a speech-to-text model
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
`~/.config/localai/config.yaml`, download the bigger model into oMLX, and
restart oMLX and LocalAI:

```bash
# the 32B language model, into oMLX's model folder (~18 GB)
hf download mlx-community/Qwen2.5-32B-Instruct-4bit \
  --local-dir ~/.omlx/models/Qwen2.5-32B-Instruct-4bit
# the app matcher, into the Hugging Face cache (~2.3 GB)
hf download BAAI/bge-m3 --include "onnx/*"
```

If the app matcher is missing, LocalAI does not fail: the language model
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
set every model yourself; a misspelt profile name stops LocalAI with an
error that lists the valid ones.

oMLX also has its own memory limit (by default your RAM minus 8 GB) and
unloads the least recently used model when it runs low; see its README for
`--memory-guard`.

**Optional components.** `make install` installs only what the profiles
above need. The older in-process language-model backend
(`llm_backend: "local"`, which runs a GGUF file through llama.cpp instead of
oMLX) is not installed by default; add it with `make install-llama`.

---

## CLI commands

Both commands are **pipeable**: stdout contains only the result; progress goes to stderr (silence with `2>/dev/null`).

### `localai-transcribe`

Transcribe an audio or video file using `faster-whisper`. Accepts anything PyAV can decode (`.opus`, `.m4a`, `.mp3`, `.wav`, `.flac`, `.mp4`, `.mov`, …).

```bash
localai-transcribe AUDIO_FILE [--format text|json|srt]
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
| `--model large-v3` | Override Whisper model (`tiny`, `base`, `small`, `medium`, `large-v3`) |
| `--copy` | Also copy the result to the macOS clipboard |
| `--output FILE` | Write to a file instead of stdout |

**Examples:**

```bash
localai-transcribe meeting.m4a                          # → transcript on stdout
localai-transcribe video.mp4 --format srt --output sub.srt
localai-transcribe interview.opus --model large-v3 --copy
```

### `localai-llm`

Run a prompt through the configured local LLM. Accepts the prompt as an argument, from stdin, or both (concatenated).

```bash
localai-llm [PROMPT] [--system "..."]
                     [--model PATH]
                     [--stream]
                     [--copy]
                     [--max-tokens N]
                     [--temperature 0.0-1.0]
```

| Flag | Description |
|------|-------------|
| `--system, -s` | System prompt override (replaces config default) |
| `--model PATH` | Path to a GGUF model (overrides config) |
| `--stream` | Print tokens as they're generated |
| `--copy` | Copy the response to the clipboard |
| `--max-tokens` | Cap response length (default 512) |
| `--temperature` | Sampling temperature (default 0.7; use 0.1 for deterministic output) |

**Examples:**

```bash
# Direct prompt
localai-llm "Explain TCP in one sentence."

# Stdin
echo "What is the capital of France?" | localai-llm

# System-prompt override (Llama 3.1 follows this well; Mistral 7B Q4 ignores it)
localai-llm --system "Always respond in pirate speak." "What is 2+2?"

# Strict JSON output
echo "Hi! Reminder: meeting tomorrow at 10am, bring Q1 numbers." \
  | localai-llm --temperature 0.1 \
                --system 'Output JSON only: {"summary": string, "action_items": string[]}'
```

### Composing them

```bash
# Voice memo → summary in clipboard
localai-transcribe memo.m4a 2>/dev/null \
  | localai-llm --system "Summarize in 3 bullet points." --copy

# Audio → translation
localai-transcribe audio.opus 2>/dev/null \
  | localai-llm --temperature 0.1 \
                --system "You are a translator. Output ONLY the Polish translation. No explanation."

# Read a file, ask a question about it
cat notes.txt | localai-llm "Summarize the above in one paragraph."
```

---

## Menu-bar app

Run with `make run`. An `AI` icon appears in the menu bar.

| Hotkey | Mode | What happens |
|--------|------|--------------|
| Hold `Cmd+Shift+D` | Dictation | Speech → Whisper → paste into the focused text field |
| Hold `Cmd+Shift+A` | Assistant | Speech → Whisper → LLM → spoken response via Piper |

Recording auto-stops 1.5 s after you stop speaking (Silero VAD), or when you release the hotkey. Hotkeys are configurable in `~/.config/localai/config.yaml`.

You can also click items in the menu to trigger dictation/assistant manually (handy if hotkeys aren't granted yet).

---

## Architecture

```
┌─ Menu bar app (rumps, main thread) ────────────────────────┐
│                                                             │
│  ┌─ Hotkey listener (pynput, daemon thread) ─┐             │
│  │   Cmd+Shift+D press → start_recording()    │             │
│  │   Cmd+Shift+D release → run_dictation()    │             │
│  └────────────────────────────────────────────┘             │
│                                                             │
│  ┌─ Pipeline (worker thread, one at a time) ─┐             │
│  │                                             │             │
│  │   AudioRecorder ──► SpeechToText ──► insert_text()       │
│  │   (sounddevice +     (faster-whisper)  (Quartz CGEvent   │
│  │    Silero VAD)                          → Cmd+V paste)   │
│  │                                                          │
│  │   AudioRecorder ──► STT ──► LLMInference ──► TTS         │
│  │                              (llama-cpp,      (Piper)    │
│  │                               Metal GPU)                 │
│  └─────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────┘
```

### Modules

| File | Role |
|------|------|
| `app.py` | Menu-bar UI (rumps), wires hotkeys to pipeline |
| `hotkeys.py` | Push-to-talk via pynput (press starts recording, release stops + processes) |
| `audio.py` | Microphone recording + Silero VAD auto-stop |
| `stt.py` | faster-whisper wrapper (CPU int8, multilingual) |
| `llm.py` | llama-cpp-python wrapper (Metal GPU offload) |
| `tts.py` | Piper TTS wrapper, with sentence-streaming for low-latency speech |
| `textinsert.py` | Save clipboard → set new text → simulate `Cmd+V` → restore clipboard |
| `pipeline.py` | Orchestrates the dictation and assistant flows |
| `cli.py` | `localai-transcribe` entrypoint |
| `cli_llm.py` | `localai-llm` entrypoint |
| `permissions.py` | Accessibility/microphone checks |
| `config.py` | YAML config loader (`~/.config/localai/config.yaml`) |
| `models.py` | Piper URL derivation, `provision_models()`, and model-path validation |

### Threading

- **Main thread**: rumps NSRunLoop (UI). Never blocked.
- **Hotkey thread**: pynput keyboard listener daemon.
- **Audio thread**: sounddevice callback + a VAD consumer thread.
- **Worker thread**: STT → LLM → TTS, one at a time, behind a lock.

The GIL is not a bottleneck — faster-whisper, llama-cpp, and Piper all release it during their C/C++ inference loops.

### Performance & timing

Every inference call and pipeline phase is instrumented and prints to **stderr** as `[timing] <label> <seconds>` lines. CLI stdout pipes stay clean.

Sample dictation run:

```
[timing] stt.load 1.842s model=base
[timing] dictation.stop_record 0.012s samples=48000
[timing] stt.transcribe 0.451s chars=64 segments=1 audio_s=3.0
[timing] dictation.stt 0.452s
[timing] dictation.insert 0.183s chars=64
[timing] dictation.total 0.654s (stop_record=0.012s, stt=0.452s, insert=0.183s)
```

Sample assistant run:

```
[timing] dictation.stt 0.451s
[timing] llm.stream 4.231s out_tok=87 ttft=0.182s tok/s=20.6
[timing] tts.synthesize 0.314s chars=152 audio_s=6.4
[timing] tts.play 6.412s samples=141312
[timing] assistant.llm_tts 6.730s
[timing] assistant.total 7.205s (stop_record=0.011s, stt=0.451s, llm_tts=6.730s)
```

Server requests log a per-endpoint line and surface the wall-clock total in the `X-Timing-Total` response header:

```
INFO:localai.server:[timing] http POST /transcribe 0.512s status=200
```

Disable all timing output with `LOCALAI_TIMING=0` (e.g. for benchmarks where stderr noise matters).

---

## Models

### Where each model comes from

Models reach this machine three different ways. Conflating them is what made
the old `make download-models` misleading — it fetched a 4.4 GB LLM the config
had already deprecated, and the wrong TTS voice.

| Model | Used for | Provisioned by | Size |
|-------|----------|----------------|------|
| Piper voice (e.g. `pl_PL-gosia-medium`) | TTS | **`make models`** — this repo. The URL is derived from `models.tts_model`, so it always fetches the voice your config names | ~64 MB |
| Whisper (e.g. `mlx-community/whisper-large-v3-turbo`) | STT | **automatic** on first use → `~/.cache/huggingface/hub/` | ~1.5 GB |
| openWakeWord (e.g. `hey_jarvis`) | wake word | **automatic** — ships inside the installed package | ~2 MB |
| `silero_vad.onnx` | end-of-speech detection | **automatic** on first capture → models dir | ~2 MB |
| `llm_remote_model` (e.g. `Qwen2.5-32B-Instruct-4bit`) | LLM | **oMLX**, from its own store at `~/.omlx/models` | ~18 GB |
| `llm_intent_fast_model` (e.g. `gemma-4-e4b-it-4bit`) | fast intent classification | **oMLX** | ~4 GB |

```bash
make models    # fetch what this repo owns; report the status of the rest
make doctor    # verify all three classes, including that oMLX has the models
```

**oMLX is a separate service** (Homebrew) and this repo never provisions it.
It has no `pull` subcommand — it serves any subdirectory of its model dir that
contains `config.json` + `*.safetensors`, so weights go in like this:

```bash
hf download mlx-community/Qwen2.5-32B-Instruct-4bit \
  --local-dir ~/.omlx/models/Qwen2.5-32B-Instruct-4bit
omlx start
```

`localai-doctor` checks that oMLX is listening and that both configured models
are present, and prints exactly this command when one is missing. It probes
oMLX **without credentials** — an unauthenticated 401 already proves the
server is up — so it never reads the API key in `~/.omlx/settings.json`.

**No LLM is downloaded automatically any more.** `llm_backend: remote` is the
supported path; the in-process llama-cpp GGUF backend is deprecated. If you
are reviving it, fetch a GGUF manually as described below and set
`models.llm_model`.

### Adding a different LLM

Any GGUF file works. Recommended alternatives we've tested or vetted:

| Model | URL | Size | Notes |
|-------|-----|------|-------|
| **Llama 3.1 8B Instruct Q4_K_M** ⭐ | [`lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF`](https://huggingface.co/lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF) → `Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf` | 4.9 GB | Excellent system-prompt following. Recommended default. |
| Mistral 7B Instruct v0.3 Q4_K_M | [`TheBloke/Mistral-7B-Instruct-v0.2-GGUF`](https://huggingface.co/TheBloke/Mistral-7B-Instruct-v0.2-GGUF) | 4.4 GB | Smaller, faster, but ignores system prompts in our tests. |
| Phi-3 Mini 4K Instruct | [`microsoft/Phi-3-mini-4k-instruct-gguf`](https://huggingface.co/microsoft/Phi-3-mini-4k-instruct-gguf) | ~2.3 GB | Tiny, surprisingly capable, fast. |
| Qwen2.5 7B Instruct | [`bartowski/Qwen2.5-7B-Instruct-GGUF`](https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF) | ~4.7 GB | Strong reasoning, good at code and structured output. |

**Manual download:**

```bash
curl -fL --progress-bar \
  -o ~/.local/share/localai/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf \
  "https://huggingface.co/lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
```

Then point `models.llm_model` in your config at the new file:

```yaml
models:
  llm_model: "~/.local/share/localai/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
```

Or override per-command without editing the config:

```bash
localai-llm --model ~/.local/share/localai/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf "..."
```

#### Quantization quick guide

GGUF files come in different precisions; the part after the last `.` (`Q4_K_M`, `Q5_K_M`, `Q8_0`, `F16`) is the quantization level.

| Level | Size (7-8B model) | Quality | Use when |
|-------|-------------------|---------|----------|
| `Q3_K_S` | ~3 GB | Lower | Memory-constrained |
| `Q4_K_M` | ~4.5 GB | Good | **Default — best size/quality tradeoff** |
| `Q5_K_M` | ~5.5 GB | Very good | More headroom |
| `Q8_0` | ~8 GB | Near-lossless | Best quality you'll hear locally |
| `F16` | ~14 GB | Lossless | If you have the RAM and want max quality |

### Adding a different TTS voice

Piper has 100+ voices in 30+ languages at [`rhasspy/piper-voices`](https://huggingface.co/rhasspy/piper-voices/tree/main).

To install Polish voice "Darkman" for example:

```bash
DEST=~/.local/share/localai/models
curl -fL -o "$DEST/pl_PL-darkman-medium.onnx" \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/pl/pl_PL/darkman/medium/pl_PL-darkman-medium.onnx"
curl -fL -o "$DEST/pl_PL-darkman-medium.onnx.json" \
  "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/pl/pl_PL/darkman/medium/pl_PL-darkman-medium.onnx.json"
```

Then in your config:

```yaml
models:
  tts_model: "~/.local/share/localai/models/pl_PL-darkman-medium.onnx"
  tts_config: "~/.local/share/localai/models/pl_PL-darkman-medium.onnx.json"
```

The URL pattern is:

```
https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/<lang>/<lang_LANG>/<voice>/<quality>/<lang_LANG>-<voice>-<quality>.onnx
```

### Switching the Whisper model

`faster-whisper` downloads STT models automatically on first use (cached at `~/.cache/huggingface/hub/`). To change which one:

```yaml
models:
  whisper_model: "large-v3"   # tiny | base | small | medium | large-v3
  whisper_language: null      # null = auto-detect, or "pl", "en", "es", …
```

| Model | Size | Multilingual quality | Speed |
|-------|------|----------------------|-------|
| `tiny` | 39 MB | Poor for non-English | Fastest |
| `base` | 74 MB | OK English, weak elsewhere | Very fast |
| `small` | 244 MB | Decent for major languages | Fast |
| `medium` | 769 MB | Good for major languages | Moderate |
| `large-v3` | 2.9 GB | Excellent across all languages | Slower (still real-time on M-series) |

For Polish/Spanish/multilingual content, **use `large-v3`**. For English-only dictation, `base.en` is much faster and good enough.

---

## Apple Shortcuts integration

The two CLI commands are designed for shell pipelines, which makes them easy to wire into Shortcuts via the **Run Shell Script** action.

The full path to each binary is `<localai>/.venv/bin/localai-transcribe`, where `<localai>` is the absolute path to wherever you cloned this repo. Get it with `pwd` from the repo root, then substitute it into the snippets below — Shortcuts doesn't inherit your shell `PATH`, so absolute paths are required.

```
<localai>/.venv/bin/localai-transcribe
<localai>/.venv/bin/localai-llm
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
   <localai>/.venv/bin/localai-transcribe "$1" --copy 2>/dev/null
   ```
4. (Optional) Add **Show Notification** with text `Transcript copied`.

→ Now: right-click any audio in Finder → **Quick Actions** → **Transcribe Audio**.

### Shortcut 2 — Voice memo → summary in clipboard

1. New Shortcut: `Summarize Voice Memo`. Receive: *Audio Files*.
2. **Run Shell Script**:
   ```bash
   <localai>/.venv/bin/localai-transcribe "$1" 2>/dev/null \
     | <localai>/.venv/bin/localai-llm \
         --temperature 0.1 \
         --system "Summarize this voice memo in 2-3 sentences. Output only the summary." \
         --copy 2>/dev/null
   ```
3. Add **Show Notification**: `Summary copied`.

### Shortcut 3 — Transcribe and save next to original

```bash
INPUT="$1"
OUTPUT="${INPUT%.*}.txt"
<localai>/.venv/bin/localai-transcribe "$INPUT" --output "$OUTPUT" 2>/dev/null
echo "$OUTPUT"
```

The Shortcut's output is the new file's path, so you can chain it into **Show in Finder** or **Open File**.

### Shortcut 4 — Translate audio file to Polish

```bash
<localai>/.venv/bin/localai-transcribe "$1" 2>/dev/null \
  | <localai>/.venv/bin/localai-llm \
      --temperature 0.1 \
      --system "You are a translator. Output ONLY the Polish translation of the user's text. No explanation, no greeting." \
      2>/dev/null
```

The shortcut's output is plain text; pipe it into **Copy to Clipboard**, **Quick Look**, **Send Message**, etc.

### Tips

- Always use absolute paths to the binaries — Shortcuts doesn't inherit your shell PATH.
- `2>/dev/null` keeps stderr noise (model loading messages) from polluting the next action.
- The first call after a reboot is slow (cold model load). Subsequent calls are fast because macOS caches the model files in disk cache.
- For maximum security, build the standalone `.app` bundle (`make app`) and grant Accessibility only to that app, not to Terminal — see *Permissions* below.

---

## Permissions

### What needs what

| Permission | Required for | Where to grant |
|------------|--------------|----------------|
| **Microphone** | All audio recording (menu-bar app, `localai-transcribe` does NOT need this — it reads files) | System Settings → Privacy & Security → Microphone |
| **Accessibility** | Global hotkeys + simulating Cmd+V to paste into focused fields | System Settings → Privacy & Security → Accessibility |
| **Input Monitoring** | Global hotkeys (in some macOS versions) | System Settings → Privacy & Security → Input Monitoring |

### Why granting Terminal Accessibility is risky

If you grant the Terminal app Accessibility, **every command run in Terminal** gets accessibility powers — that includes anything you `pip install`, run via `npx`, etc. For a development setup that's fine; for daily use it's too broad.

### Better: build a standalone `.app`

```bash
make app
# Move dist/LocalAI.app to /Applications, launch it from Finder.
# Grant Accessibility to ONLY "LocalAI" — leave Terminal disabled.
```

The bundle uses `LSUIElement = true`, so it's menu-bar-only (no dock icon). The CLI commands (`localai-transcribe`, `localai-llm`) never need Accessibility — they only read files and print text — so they continue to work from Terminal regardless.

---

## Configuration reference

`~/.config/localai/config.yaml`. All sections are optional; missing values fall back to defaults.

```yaml
hotkeys:
  dictation: "<cmd>+<shift>+d"    # Push-to-talk for dictation
  assistant: "<cmd>+<shift>+a"    # Push-to-talk for voice assistant

models:
  whisper_model: "large-v3"
  whisper_language: null          # null = auto-detect

  llm_model: "~/.local/share/localai/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
  llm_n_gpu_layers: -1            # -1 = offload everything to Metal
  llm_context_length: 4096

  tts_model: "~/.local/share/localai/models/en_US-amy-medium.onnx"
  tts_config: "~/.local/share/localai/models/en_US-amy-medium.onnx.json"

audio:
  sample_rate: 16000
  channels: 1
  vad_threshold: 0.5              # Silero confidence (0.0-1.0)
  silence_duration: 1.5           # Seconds of silence to auto-stop
  max_duration: 30.0              # Max recording length

models_dir: "~/.local/share/localai/models"
system_prompt: "You are a helpful assistant. Be concise."
```

Override the config location by setting `LOCALAI_CONFIG=/path/to/config.yaml`.

---

## License

MIT for this project's code.
Bundled / downloaded models retain their respective upstream licenses (see the *Models* section above).
