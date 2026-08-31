# Memo routing eval — can a small model decide where a memo goes?

**Question:** background triage has to classify voice memos. Can
`gemma-4-e4b-it-4bit` do it, or does routing have to escalate to
`Qwen2.5-32B-Instruct-4bit`?

The answer is load-bearing rather than a preference. A small model never
forces a model swap in oMLX (`model_fallback: false`,
`max_model_memory: auto`), so background work on it never evicts the 32B
out from under an interactive voice command. If routing needed the 32B,
background triage and foreground dispatch would compete for one resident
model and the concurrency design changes shape.

**TL;DR:**
- **gemma is enough. Escalation is not warranted.** It routed 11/11 on the
  labelled set, found all three memos that had a real vault, and sent
  nothing to a vault that should not have had it.
- **Its gate errors are all in the safe direction.** 18/25 on keep-vs-noise,
  and every miss is noise let through — never an idea dropped. The 32B is
  *not* safe there: it discarded a real memo.
- **The 32B is 4–7× slower and no better overall.** 80% on the gate (two
  cases better), 90% on routing (one false vault), p50 2.0s/4.6s against
  gemma's 0.45s/0.68s.
- **Accuracy falls off a cliff as the option set grows.** Three described
  options: 11/11. Four described options: 5/8. Nine bare labels:
  degenerate — it answered "AI and technology" for every memo including
  tango practice notes. Keep choice sets small and describe every option.
- **94% of substantive memos have no vault.** 110 distinct memos → 83 pass
  the gate → 78 route to `none`. That is a finding about the corpus, not
  about the classifier.

Harness: [`scripts/bench_route.py`](../scripts/bench_route.py). Labels:
[`scripts/route_eval_labels.json`](../scripts/route_eval_labels.json).
Transcripts stay in `~/VoiceMemoTranscripts` and out of the repo — they
are personal recordings, and an eval on one person's voice and corpus does
not travel anyway (same argument as [`stt-eval-corpus.md`](stt-eval-corpus.md)).

## Numbers

25 hand-labelled memos, stratified by length so the junk is represented —
"is this even an idea" is half the task. Two stages mirroring
`/intent_fast`: `keep|noise`, then `vault|none`.

|                          | gemma-4-e4b-it-4bit | Qwen2.5-32B-Instruct-4bit |
|--------------------------|---------------------|---------------------------|
| gate (keep/noise)        | 18/25 · 72%         | 20/25 · 80%               |
| vault (of gate-agreed)   | 11/11 · 100%        | 9/10 · 90%                |
| memos with a home, found | 3/3                 | 3/3                       |
| false vault assignments  | 0                   | 1                         |
| gate p50 / p95           | 452 / 698 ms        | 2019 / 5776 ms            |
| vault p50 / p95          | 684 / 943 ms        | 4613 / 7267 ms            |
| whole 25-case run        | ~30 s               | 2 m 18 s                  |

Stage B is scored only where the gate agreed with the oracle. A memo the
gate wrongly dropped is already a stage-A miss; counting it against
routing as well would hide which stage is weak.

Repeated at temperature 0 — identical results, so these are not noise.

## Why the gate looks worse than it is

All seven gemma gate errors are noise classified as keep. Zero keeps
dropped. Every unambiguous case — Whisper hallucinating `"Oh"`,
`"The End"` twenty times, `"Ban"` sixty times, Korean syllables on a
Polish recording — was caught correctly. The disagreements are judgment
calls a person could go either way on: a recording of making dinner, half
of a conversation with someone else, a test recording that says it is a
test.

For this system that is the right failure direction. An over-keeping gate
costs one row in a searchable library. A dropping gate loses a thought.

## The option-count cliff

The same model, the same corpus, three framings:

| Framing | Result |
|---|---|
| 3 options, each described, `none` explicitly encouraged | 11/11 |
| 4 options, each described | 5/8 |
| 9 options, bare label strings | degenerate — one answer for everything |

The nine-way version answered `"AI and technology"` for tango class notes,
for a personal backlog of accounting and debts, and for a Notion tooling
idea. It was not classifying; it was picking a fixed option. The failure
is silent: every answer is well-formed and from the allowed set, and the
aggregate looked like a finding (`92% AI and technology`) until it was
checked against memos that had been read.

Two consequences for anything built on this:

- **Describe every option.** Bare labels are not a classification prompt.
- **Keep the set small, and re-measure when it grows.** Vault routing works
  at three. It has not been shown to work at eight, and the failure mode
  when it stops working produces confident, well-formed, wrong answers
  rather than errors.

## The corpus does not match the vaults

Running the working three-option router over everything:

```
110 distinct memos
 → 83 pass the gate
    → 78 route to `none`
    →  4 zettlekasten, 1 humankindintheloop
```

Five of eighty-three. The router is not the missing piece; the
destinations are. Reading the labelled sample, the largest single cluster
is tango and dance practice notes, which neither vault covers.

An attempt to measure that distribution across the whole corpus is what
produced the degenerate nine-way result above, so **the cluster sizes are
not measured** — only observed in a 25-memo sample. Getting a real number
needs either a described, small option set validated the same way, or
labelling by hand.

The design consequence is larger than a number would be: a triage loop
built on today's vaults would answer "no home" for roughly nineteen out of
twenty memos, and a queue that is almost always empty teaches you to stop
looking at it.
