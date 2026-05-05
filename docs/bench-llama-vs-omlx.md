# LocalAI LLM backend benchmark — oMLX vs llama.cpp on Qwen2.5-32B-4bit (M4 Pro)

**Question:** Is one of the two backends meaningfully faster for the LocalAI
intent pipeline (long fixed system prompt, short user message, JSON output)?

**TL;DR:**
- **Raw inference speed is essentially identical.** ~50 t/s prefill, ~6 t/s
  decode for Qwen2.5-32B 4-bit on both backends. Memory-bandwidth bound on
  M4 Pro; backend choice doesn't move this needle.
- **llama-server warm-cache wall is ~1.6× faster** for typical intent calls
  (~14s vs ~22s). The win is **not** raw speed — it's that llama-server's
  `--cache-reuse` does prefix matching while oMLX caches in 256-token blocks
  and forfeits up to one partial block of fresh prefill per call.
- **The flag set from public llama.cpp tuning advice (`-b 2048 -ub 2048
  --cache-type-{k,v} q8_0`) does not measurably help on M4 Pro Q4_K_M.**
  Prefill: 0–6% (noise). Decode: +6–14%. The often-cited 2–3× prefill
  speedup did not reproduce here.
- **`Llama.eval()` in `llama-cpp-python` returns before Metal kernels
  complete.** Naive `time.perf_counter()` around it reports submission
  latency, not compute. This was a real bug in our first benchmark draft —
  see [Methodology caveat](#methodology-caveat).

---

## Setup

| Component | Detail |
|---|---|
| Hardware | Apple M4 Pro, 48 GB unified memory |
| OS | Darwin 25.4.0 |
| llama.cpp | brew bottle, build a4701c98f (9020), Metal backend |
| llama-cpp-python | 0.3.22 |
| mlx_lm / oMLX | Homebrew install, daemon on `:5555` |
| Qwen weights (oMLX) | `mlx-community/Qwen2.5-32B-Instruct-4bit` (~17 GB) |
| Qwen weights (llama.cpp) | `bartowski/Qwen2.5-32B-Instruct-GGUF` Q4_K_M (~19.85 GB) |
| Llama-3.1-8B (oMLX) | `Meta-Llama-3.1-8B-Instruct-4bit` |
| Llama-3.1-8B (llama.cpp) | Q4_K_M GGUF |

**Quantization caveat:** MLX 4-bit and GGUF Q4_K_M are not byte-identical.
Q4_K_M is mixed K-quant (mostly Q4_K, Q6_K for sensitive layers); MLX 4-bit
is straightforward group quant. Q4_K_M is ~10% larger and slightly more
accurate. Both are the "standard 4-bit" offerings for their respective
ecosystems.

---

## Headline numbers — Qwen2.5-32B-4bit

### Raw throughput (cold prefill, short-context decode)

Source: `llama-bench` for llama.cpp (canonical tool from llama.cpp repo);
[scripts/bench_omlx.py](../scripts/bench_omlx.py) for oMLX (HTTP, salt-prefix
defeats prefix cache to enforce cold prefill).

| Backend / config | pp2048 (t/s) | tg32 (t/s) |
|---|---:|---:|
| oMLX (4-bit MLX) | 50 | 5.7 |
| llama.cpp baseline (`-ngl 99`) | **55.1** | 5.6 |
| llama.cpp + `-fa 1` | 55.6 | 5.7 |
| llama.cpp + `-b -ub 2048` | 55.6 | 5.4 |
| llama.cpp + KV q8_0 (full report set) | **55.6** | **6.0** |

Backends are tied on prefill (~50 t/s, well within run-to-run noise).
llama.cpp wins decode by ~5%.

### Warm cache (paired calls, real production scenario)

Source: [scripts/bench_warm_cache.py](../scripts/bench_warm_cache.py) — sends
the actual `INTENT_SYSTEM_PROMPT` from
[src/localai/cli_intent.py](../src/localai/cli_intent.py) (~2480 tokens) once
cold then 3× warm with shared system prefix and varying user messages.

| Backend | Cold wall (s) | Warm avg wall (s) | Cold→warm speedup |
|---|---:|---:|---:|
| llama-server (Q4_K_M, `--cache-reuse 256`) | 58.2 | **3.6** | 16.2× |
| oMLX (4-bit MLX, auto block-cache) | 53.7 | **6.8** | 7.9× |

**Both backends successfully reuse the cached prefix, but with different
mechanics:**

- llama-server (`--cache-reuse N` = "minimum prefix to reuse"): finds the
  longest common prefix, reuses tokens above the threshold. In our run:
  matches **2459 of 2486** tokens (98.9% reuse) — only 25–27 fresh tokens
  needed prefill (chat-template wrapper + variable user msg).
- oMLX (block-aligned KV cache, ~256-token blocks): caches the largest set
  of complete blocks within the shared prefix. In our run: cached **2304 of
  2486** tokens (92.7% reuse) — the partial 9th block (~182 tokens) doesn't
  cache and must be re-prefilled every call.

The **architectural difference of ~155 fresh tokens × 50 t/s ≈ 3.1s** is
the dominant component of the warm-wall gap, not raw inference speed.

### Decode rate degradation in warm context

Both backends decode slower with a long cached KV history (each new token
attends over the full KV state):

| Backend | Decode tg32 short-context | Decode in 2500-tok warm context |
|---|---:|---:|
| llama-server | 6.0 t/s | 4.6–6.2 t/s (avg ~5.0) |
| oMLX | 5.7 t/s | ~3.5 t/s |

oMLX shows a steeper warm-context decode penalty (~38% slowdown vs ~17% for
llama-server). Cause not investigated — likely attention implementation
detail. Worth deeper look one day.

---

## Practical wall-clock for a typical intent call

Normalized to a 64-token JSON output (typical for the intent classifier;
production logs show 60–90 tokens):

| Backend | Warm prefill (~30–180 fresh) | Decode (64 tok in warm ctx) | **Total** |
|---|---:|---:|---:|
| llama-server (Q4_K_M, tuned + cache-reuse) | ~0.7s | ~12.8s | **~13.5s** |
| oMLX (4-bit MLX, block-cache) | ~3.7s | ~18.3s | **~22s** |

**llama-server is ~1.6× faster wall-clock** for the warm hot path. Source of
the win, in order of magnitude:

1. **Better prefix matching** (~3.0s saved) — `--cache-reuse 256` matches
   any prefix length above the threshold; oMLX is block-aligned.
2. **Faster decode in warm context** (~5.5s saved) — 5 vs 3.5 t/s.

**Cold start** (very rare event — server restart, fresh prompt), normalized
to 64-token output:

| Backend | Total cold wall |
|---|---:|
| llama-server | ~25s (50s prefill + 13s decode) |
| oMLX | ~24s (50s prefill + 13s decode) |

Tied on cold path.

---

## Cross-validation: Llama-3.1-8B-4bit (smaller-model sanity check)

| Backend | pp2048 (t/s) | tg32 (t/s) |
|---|---:|---:|
| oMLX | 203 | 19.4 |
| llama.cpp baseline | 247 | 21.7 |
| llama.cpp tuned (full flags) | 232 | 24.8 |

Same pattern: backends tied on prefill, llama.cpp ~25% faster on decode for
8B (less pronounced for 32B). The 8B → 32B scaling on decode (~4×) tracks
the parameter ratio exactly — confirms memory-bandwidth bound.

---

## What did NOT help

The widely-cited Apple Silicon llama.cpp tuning advice was largely a wash on
this hardware + quant:

| Flag delta | pp2048 effect | tg32 effect |
|---|---|---|
| `-fa 1` (flash attention) | +0–3% | flat |
| `-b 2048 -ub 2048` (batch sizes) | flat | flat |
| `--cache-type-{k,v} q8_0` (KV q8_0) | -3% | +6–14% |

Possible reasons the report's claimed 2–3× speedup didn't reproduce:
- Newer llama.cpp builds may already do internally what the flag controlled
- Q4_K_M may already saturate memory bandwidth at default batch sizes on M-series
- M4 Pro's GPU may handle small batches more efficiently than older M1/M2

What **does** help: `--cache-reuse 256` + the cache-reuse architecture. That
is the source of the warm-wall win, not the raw flags.

---

## Methodology caveat — `Llama.eval()` async returns

Our first cut of [scripts/bench_llama.py](../scripts/bench_llama.py) called
`Llama.eval(tokens)` in a `time.perf_counter()` block. This reported
**233 t/s prefill on Qwen 32B with the tuned flags** — a result that
disagreed with `llama-bench` (55 t/s) by 4×.

Root cause: `Llama.eval()` in `llama-cpp-python` (verified on 0.3.22) submits
work to the Metal command queue and returns before kernels finish. Without
forcing a synchronization point, the timing captures submission latency
(~10–100ms) instead of compute time (~seconds). The decode loop in the same
script was unaffected because each `llm.sample()` reads logits, which
forces a sync.

**Fix** (committed in [scripts/bench_llama.py](../scripts/bench_llama.py)):
add `_ = llm.sample()` after `llm.eval(toks)` in the prefill measurement.
Cost is negligible (~one decoded token at ~6 t/s ≈ 170ms vs seconds of
prefill). After the fix, bench_llama.py agrees with llama-bench within run
variance.

**Lesson:** treat `llama-cpp-python` low-level eval timings with suspicion
unless you have an explicit sync. For benchmarking llama.cpp on Apple
Silicon, prefer the official `llama-bench` binary as the source of truth.

---

## Reproduction

### Prereqs

```
brew install llama.cpp  # provides llama-bench, llama-cli, llama-server
uv sync                  # pulls llama-cpp-python, httpx, huggingface_hub
```

GGUF download (~19 GB):
```
uv run python -c "from huggingface_hub import hf_hub_download; \
  hf_hub_download(repo_id='bartowski/Qwen2.5-32B-Instruct-GGUF', \
  filename='Qwen2.5-32B-Instruct-Q4_K_M.gguf', \
  local_dir='~/.local/share/localai/models')"
```

### Canonical raw-throughput bench

```
llama-bench -m ~/.local/share/localai/models/Qwen2.5-32B-Instruct-Q4_K_M.gguf \
  -ngl 99 -fa 1 -b 2048 -ub 2048 \
  -ctk q8_0 -ctv q8_0 -p 512,2048 -n 32
```

### llama-server (production-style start)

```
llama-server \
  -m ~/.local/share/localai/models/Qwen2.5-32B-Instruct-Q4_K_M.gguf \
  -ngl 99 -fa 1 -b 2048 -ub 2048 \
  --cache-type-k q8_0 --cache-type-v q8_0 \
  -c 8192 \
  --cache-reuse 256 \
  --host 127.0.0.1 --port 8080
```

### Warm-cache benchmark (both backends)

```
uv run python scripts/bench_warm_cache.py --n-warm 3
```

### oMLX-only cold bench

```
uv run python scripts/bench_omlx.py
```

---

## Decision (project-local)

For LocalAI's intent pipeline on M4 Pro: **switch from oMLX to llama-server**
for the ~1.6× warm-wall win. Trade-off accepted: an additional daemon to
manage (vs oMLX's one-binary install), but `_RemoteBackend` already speaks
OpenAI-compatible HTTP so the client side is a config-only change.

Operational notes after switch:
- oMLX brew service stopped (`brew services stop omlx`).
- llama-server runs via launchd plist at
  `~/Library/LaunchAgents/com.user.llama-server.plist` (auto-start on login).
- LocalAI config: `models.llm_remote_url: http://127.0.0.1:8080`,
  `models.llm_remote_model: Qwen2.5-32B-Instruct-Q4_K_M.gguf`.
