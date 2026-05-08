# Backlog

Future directions worth exploring. Not committed to a timeline.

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
