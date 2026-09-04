# Backlog

Future directions worth exploring. Not committed to a timeline.

## Where the capture → note loop stands

Working end to end. Annotation runs itself; generation is manual by
design (see CLAUDE.md > Workflows for why):

```
iPhone → vmfetch → vmtranscribe → localai-ingest → localai-workflow triage
                                                     ↓  vault + gate annotated
                                                   localai-workflow propose
                                                     ↓  offers annotated on the item
─────────────────────────────────── one 15-minute timer, unattended ────
                                                     ↓  by hand, still
                                                   localai-workflow <name>
                                                   note in a vault, one commit per run
```

The line is the invariant: everything above it is annotation, which
creates nothing and converges. Below it, something is generated every
time, and a person is what bounds that.

157 items · 22 through class-note · 7 through idea-note · 1 proposal in
triage. Two vault workflows and one global one. The seventh idea-note is
the first note in this system produced by a click rather than a command.

## Next, in order

**1. Schedule triage and propose.** ✅ Done — stages four and five of
`vmpipeline.sh`. A quiet pass writes nothing and costs 0.33s; a sleeping
backend logs and exits 0 rather than reporting the pipeline broken. See
CLAUDE.md > Workflows > Scheduled.

**2. Run a workflow from the inbox.** ✅ Done — `POST /workflows/run`, and
the offer chip in the library table *is* the button. The proposal is the authorisation; the
run takes the item's whole group; runs are in-memory and the durable
record is the item's `stages` entry. See CLAUDE.md > Workflows > Taking
an offer.

**3. Durable runs.** Reduced in scope by (2), not solved by it. The click
returns immediately and a crash is *safe* — an unfinished run leaves no
stage record, which reads as "not done" — but it is not *visible*: the
run vanishes with the server and nothing says it was interrupted. What is
still missing is a persisted run journal, so that history survives a
restart and a note orphaned between the vault write and the stage record
can be found. The `running`/`review`/`failed` lanes stay unused until
there is something durable to put in them.

**4. Admission control.** Only once background work is real. Two classes,
background at 1, interactive bypassing. Foreground commands are already
concurrent and bounded (see CLAUDE.md > Concurrency in the menu app);
what is missing is the *background* class, so a triage pass cannot slow a
spoken command.

## Known gaps

- **The two doors into the inbox behave differently.** `/inbox/ingest`
  computes a content hash and makes items routable; `/inbox/add` does
  neither, so all 42 skill items have no hash, no triage, no proposals.
  That is an artifact of build order, not a decision. The `uid` that would
  link a skill item to its own utterance is still unpassed.
- **A false negative is now unreachable.** `20260903 121226` opens with
  the word *Pomysł* and describes a voice-driven meta-harness; `idea-note`
  answered no. Before the click that cost nothing — you could always run
  the workflow by hand. Now the endpoint refuses anything not proposed,
  by design, so a wrong `no` is the difference between an item that can
  be acted on and one that cannot. Two ways out, and they are not the
  same: sharpen the description (the lever that already took `class-note`
  from 2 proposals to 15), or add an explicit *override* that runs an
  unproposed workflow and records that a person, not a classifier, chose
  it. The second is only safe if it is visibly a different act.

- **The multi-offer path is untested by real data.** Two workflows come
  out disjoint on this corpus (15 / 6 / 0 overlap). A third that overlaps
  an existing one would exercise it — a reflection workflow would compete
  with `class-note` on the tango memos that are really about
  self-consciousness rather than technique.
- **Three recordings are in the dead letter** past `MAX_ATTEMPTS`
  (`moov atom not found`). Nothing will ever retry them; `/status` is the
  only thing that mentions them.
- **Review capacity is still unmeasured.** The original review's Q6 asked
  the system to observe the user's throughput rather than assume it.
  Stage records now make accept-without-edit measurable, and nothing
  measures it yet.

## Model choice for generation

Qwen2.5-32B drifts out of Polish roughly once in fourteen long
generations — caught by `reject:` now, but it costs a retry — and takes
~90s per note. `propose-vault`'s analysis was weak enough to be worth
re-running: it proposed a 6-memo cluster while rejecting others as "too
few", and its numbers did not add up. `backend: haiku` on the generative
workflows is one line each, seconds instead of minutes, and better
Polish. The reason to hesitate is that these are personal recordings and
local was the deliberate default.

## Wake-word on CoreML / ANE

Replace the openWakeWord ONNX-runtime path (currently CPU) with a CoreML
model running on the Apple Neural Engine. Goals:

- Lower power draw for the always-on listening loop (laptop on battery).
- Lower CPU contention with the audio callback / main thread.
- Stays consistent with the broader oMLX-on-ANE direction.

Sketch:

- Convert openWakeWord's "hey jarvis" model (TFLite/ONNX) to Core ML via
  `coremltools`. The architecture is small (~2 conv layers + GRU); should fit
  on ANE without falling back to CPU.
- Wrap the converted model in a small Python helper using `coremltools`'
  prediction API; replace the call inside [wake_listener.py](src/localai/wake_listener.py).
- Bench: ANE power draw vs CPU at idle (most of the time mic is silent).
  Most savings come from VAD-gating wake-word inference in the first place
  (already done) — the marginal ANE win may be smaller than expected on
  M-class chips, where CPU efficiency cores are already cheap.
- Open question: does `coremltools` Python runtime actually pin to ANE, or
  does it fall back to GPU/CPU based on op support? Verify with
  `MLModel.compute_unit = .neuralEngine` and `Instruments → Neural Engine`.

## Intent classification: embedding + kNN

Replace (or complement) the LLM-based `/intent_fast` classifier with a
lookup over sentence embeddings of labelled examples.

- Build a small labelled corpus (~30–50 examples per intent — could
  bootstrap from [scripts/bench_intent_fast.py](scripts/bench_intent_fast.py)'s `CASES`).
- Embed each example with a small MLX-friendly model (e.g.
  `mlx-community/multilingual-e5-small` or `paraphrase-multilingual-MiniLM-L12-v2`).
- At inference: embed the user utterance, find the k nearest labelled
  examples by cosine similarity, vote the intent.
- Latency target: <50ms warm (single forward pass through a small encoder
  + brute-force kNN over a few hundred vectors).
- Pros: deterministic, easy to add new intents/examples (just append to the
  corpus, no retraining), great recall on phrasings in the corpus.
- Cons: poor generalization to phrasings far from any example; needs
  curation. Probably best as a "fast lane" with LLM fallback for low-confidence.
- Architecture: same shape as the current LLM/regex/escalate pipeline —
  add as a stage between the regex shortcut and the LLM `/intent_fast` call.
