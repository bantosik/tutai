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
- **The corpus was the problem, not the classifier.** With two vaults, 78
  of 83 substantive memos routed to `none` — 94% homeless. Adding
  `~/tangovault` took that to 67% in one step: 21 memos found a home.
  Fifty-six still have none, so this is not finished, but the direction is
  measured rather than guessed.

Vaults come from `config.yaml` (`AppConfig.vaults`), the same registry
production routes against, so the eval cannot pass by measuring a list
nobody uses. Whether a vault is safe to write to is asked of git at run
time and never declared in config.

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

## The corpus did not match the vaults

Running the router over everything, before and after `~/tangovault`:

```
two vaults                        three vaults
110 distinct memos                110 distinct memos
 → 83 pass the gate                → 83 pass the gate
    → 78 none        (94%)            → 56 none        (67%)
    →  4 zettlekasten                 → 21 tango
    →  1 humankindintheloop           →  4 zettlekasten
                                      →  2 humankindintheloop
```

Five of eighty-three became twenty-seven of eighty-three by adding one
vault. The router was never the missing piece; the destinations were. A
triage loop on the two-vault registry would have answered "no home"
nineteen times in twenty, and a queue that is almost always empty teaches
you to stop opening it.

Fifty-six memos still have nowhere to go, so the registry is not finished.
What they are about is **not measured** — the attempt to measure it is the
degenerate nine-way result above.

## A negative result: the vocabulary hint

The memos are spoken in Polish and Whisper mangles the domain vocabulary
badly — one tango note renders *ciężar nogi wolnej* (the free leg's
weight) as *księdza Rynowi Wolnej* (a priest's). The vault descriptions
are in English. An obvious fix is to name the Polish terms in the
description.

Tried, three ways, on the 25-case set:

| tango description | scored | found of 9 | mis-routed |
|---|---|---|---|
| English only | 8/11 | 6 | **0** |
| + Polish vocabulary | 8/11 | **7** | 2 |
| + vocabulary + "route here even when words came out wrong" | 8/11 | **7** | 2 |

It recovers the mangled class notes and costs two false homes. The score
does not move. On 25 cases with 9 positives that difference is one or two
examples — noise, not signal — and the labels being tuned against are a
draft nobody has checked.

Reverted to the English-only description, on the rule that precision
beats recall here: a memo routed to `none` stays in the library and is
searchable, while a memo routed to the wrong vault is filed somewhere you
will not look, and every false proposal spends the one resource the whole
design treats as scarce. Worth re-testing once the labels are corrected
and the set is larger — the lever is real, the measurement is not yet
good enough to pull it.
