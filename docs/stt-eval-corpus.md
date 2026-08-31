# STT eval corpus — collection guide

**Goal:** a frozen set of `(audio, ground-truth transcript)` pairs that
can score any speech-to-text backend on *your* voice, *your* mic, *your*
command vocabulary. Without it there is no way to answer "did that
change help?" for STT — today the answer is guesswork.

**Your job:** phase 1 only (collect + label). Everything after that is
mine. When the acceptance checklist at the bottom passes, say so and
I'll pick it up.

| Phase | Who | What |
|---|---|---|
| 1. Collect + label | **you** | drill session → `/annotate` → freeze |
| 2. Baseline | me | `scripts/bench_stt.py`, score current `mlx + whisper-large-v3-turbo` |
| 3. oMLX backend | me | `whisper_backend: omlx` option in `stt.py`, model pulled into `~/.omlx/models` |
| 4. Re-validate | me | same harness, both backends, written verdict |

---

## Why a drill session, not studio recordings

Do **not** record clips in QuickTime or Voice Memos. The eval has to see
the exact audio production sees: 16 kHz mono, your mic gain, Silero-VAD
head/tail trimming, wake-word bleed at the head of the file, room noise
and all. The only thing producing that is the real pipeline.

So: use the assistant normally-but-deliberately for ~45 minutes off a
prepared list. Every utterance lands in
`~/.local/share/localai/data/audio/cmd_<uid>.wav` with a matching `stt`
event, because `data_logging.enabled: true` and `save_audio: true` are
already set in your config.

## Step 1 — check logging is live

```bash
grep -A4 data_logging ~/.config/localai/config.yaml && ls ~/.local/share/localai/data/audio/ | wc -l
```

Expect `enabled: true`, `save_audio: true`, and a file count. Note the
count — it's your "before" mark.

## Step 2 — run the drill

Say each line to the assistant, wait for it to finish, move on. Speak
normally: don't over-enunciate, don't retake a fumble (fumbles are data).

Target **60 utterances**, mixed roughly like this:

| Bucket | Count | What it measures | Examples |
|---|---|---|---|
| Short PL commands | 20 | the dominant production case | *Otwórz kalkulator* · *Włącz Spotify* · *Jaka jest pogoda* |
| App / proper nouns | 10 | the failure mode that breaks dispatch | *Otwórz Brave* · *Uruchom Dyktafon* · *Otwórz Pages* |
| Diacritic-heavy PL | 10 | ą ć ę ł ń ó ś ź ż accuracy | *Zapisz wcięcie w źródle* · *Ściągnij napisy z tego filmu* |
| Longer PL dictation | 8 | 15–30 s continuous speech | dictate a short paragraph, twice |
| English commands | 6 | the mixed-language path | *Open Voice Memos* · *Summarize this* |
| Code / tech terms | 6 | jargon your skills actually see | *Wyjaśnij ten snippet* · *fact check to* |

Reuse the phrasings in `scripts/bench_intent_fast.py` (the `CASES` list)
for the command buckets — same vocabulary, so STT and intent evals stay
comparable.

**Then two special buckets, deliberately awkward:**

- **Silence / noise — 5 clips.** Trigger the wake word and say
  *nothing*, or just breathe/tap the desk until capture times out. This
  measures hallucination, the defect actually observed in the wild
  (a 32 s near-silent clip transcribed as *"Dzięki za oglądanie!"*).
  Without these clips that bug is unmeasurable.
- **Long-form — 2 clips, 2–5 min each.** Not through the wake word;
  these are for the batch path. Record or find two long audio files
  (a meeting, a podcast segment, a YouTube rip) and note their location
  — see step 4b.

## Step 3 — label in the annotator

Menu bar → **Open Inbox**'s sibling, **Open Annotator**, or
<http://127.0.0.1:8765/annotate>.

For every row from the drill:

- Transcript is verbatim correct → **✓ Correct**.
- Anything wrong — a missing diacritic, a mangled app name, invented
  words on a silent clip → **✗ Fix…** and type what you *actually said*,
  character for character.

Rules that matter for the eval:

- Ground truth is **what you said**, not what you wish the model wrote.
  If you mumbled *"otwórz kalk"*, that's the label.
- For a silent clip, the correct transcript is the **empty string**.
  Leave the transcript field blank and save. That's how hallucination
  becomes a number.
- Punctuation and casing get normalized away by the scorer, so don't
  agonize. Diacritics do **not** get normalized away — those must be
  exact.
- Don't skip rows. An unlabeled row is an unusable clip.

The UI appends to `annotations.jsonl`; the join is on `uid`:

```jsonc
// events.jsonl  — what the model produced
{"type": "stt", "uid": 7, "text": "Otwórz brave, otwórz brave.", ...}
// annotations.jsonl — your ground truth
{"type": "annotation", "uid": 7, "correct": false, "transcript": "Otwórz Brave"}
```

`correct: true` means ground truth *is* the `stt.text`. That's the whole
corpus format — nothing new to invent.

## Step 4 — freeze it (do not skip)

**`retention_days: 30` deletes your WAVs.** `DataLogger._prune()` runs on
every server and menu-bar start and unlinks any WAV older than the
cutoff ([datalog.py:550](../src/localai/datalog.py:550)). The events survive; the audio
does not. A corpus left in the data dir quietly evaporates in a month
and takes phase 4 with it.

```bash
mkdir -p ~/.local/share/localai/eval/stt-corpus/audio
cd ~/.local/share/localai/data
cp audio/*.wav ~/.local/share/localai/eval/stt-corpus/audio/
cp events.jsonl annotations.jsonl ~/.local/share/localai/eval/stt-corpus/
```

Nothing prunes `~/.local/share/localai/eval/`. Re-run the copy if you add
more clips later.

### 4b — long-form clips

```bash
cp /path/to/your/long1.wav /path/to/your/long2.wav \
   ~/.local/share/localai/eval/stt-corpus/audio/
```

Then drop a plain-text transcript next to each, same basename
(`long1.txt`), containing what's actually said. For a podcast or YouTube
rip, published captions are fine as a starting point — skim and fix the
first pass rather than typing from scratch.

### Keep it out of git

This is recordings of your voice, and the repo is a rename away from
being published. Store it at the path above (outside the repo) — that's
why the guide uses `~/.local/share/`, not `./eval/`. If you ever move it
inside the working tree, add it to `.gitignore` in the same commit.

---

## Acceptance checklist

Run this — it's the same join the harness will do:

```bash
python3 - <<'PY'
import json, pathlib
d = pathlib.Path.home() / ".local/share/localai/eval/stt-corpus"
ev = [json.loads(l) for l in (d/"events.jsonl").read_text().splitlines() if l.strip()]
an = [json.loads(l) for l in (d/"annotations.jsonl").read_text().splitlines() if l.strip()]
stt = {e["uid"]: e for e in ev if e.get("type") == "stt"}
ann = {a["uid"]: a for a in an if a.get("type") == "annotation"}
wav = {int(p.stem.split("_")[1]): p for p in (d/"audio").glob("cmd_*.wav")}
usable = [u for u in wav if u in stt and u in ann]
empty = [u for u in usable if not (ann[u].get("transcript", "") if not ann[u]["correct"] else stt[u]["text"]).strip()]
print(f"wavs={len(wav)}  labeled+joinable={len(usable)}  silence-cases={len(empty)}")
print(f"unlabeled wavs: {sorted(set(wav) - set(usable))[:20]}")
print(f"long-form: {[p.name for p in (d/'audio').glob('*.wav') if not p.name.startswith('cmd_')]}")
PY
```

Ready when:

- [ ] `labeled+joinable` ≥ **50** (60+ preferred)
- [ ] `silence-cases` ≥ **3**
- [ ] `unlabeled wavs` is empty
- [ ] 2 long-form clips listed, each with a `.txt` transcript beside it
- [ ] the corpus lives under `~/.local/share/localai/eval/`, not in the repo

Then tell me it's ready.

---

## What I do next (for reference)

**Phase 2 — baseline.** `scripts/bench_stt.py`, modeled on
`bench_intent_fast.py`: loads the corpus, runs every clip through a
backend, reports **WER** (word error rate), **CER** (character error
rate — the one that catches diacritics), **RTF** (real-time factor =
processing time ÷ audio duration), p50/p95 latency, and a
**hallucination rate** = characters emitted on the silence clips. Scores
today's `mlx + whisper-large-v3-turbo` and writes the numbers down.

**Phase 3 — oMLX backend.** A third backend class alongside `_FasterBackend`
and `MlxBackend` ([stt.py](../src/localai/stt.py)), posting to oMLX's
`/v1/audio/transcriptions` and selected by `whisper_backend: omlx`. Same
`load()/transcribe()/transcribe_with_segments()` interface, same
`[timing]` lines, so it drops into the existing dispatch with no caller
changes. Needs an ASR model in `~/.omlx/models` (a Whisper conversion for
apples-to-apples, and Qwen3-ASR as the genuinely-different candidate).
Pinned via `/admin/api/models/{id}/load` so the 32B intent model can't
evict it.

**Phase 4 — verdict.** Same harness, three configurations, one table, and
a recommendation that isn't guesswork. Expect it to also settle the two
open questions: whether Qwen3-ASR's prompt biasing beats Whisper's
`initial_prompt` on your app-name vocabulary, and whether either one
stops inventing *"Dzięki za oglądanie!"* on silence.
