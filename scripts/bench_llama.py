"""Smoke benchmark for llama-cpp-python with the local GGUF model.

Compares the current production-style config (just `n_gpu_layers=-1`, matching
[tutai.llm._LocalBackend.load](src/tutai/llm.py)) against the flag set
from the speedup report:

    -ngl 99 -fa 1 -b 2048 -ub 2048 --cache-type-k q8_0 --cache-type-v q8_0

We use llama-cpp-python's low-level `Llama.eval()` for prefill and
`Llama.sample()` + `Llama.eval([tok])` for decode, which gives a cleaner
isolation of prefill vs decode than `create_completion` (which folds both
phases into one wall-clock).

Usage:
    uv run python scripts/bench_llama.py
    uv run python scripts/bench_llama.py --model /path/to/model.gguf
"""

from __future__ import annotations

import argparse
import gc
import time
from pathlib import Path

DEFAULT_MODEL = "~/.local/share/tutai/models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
GGML_TYPE_Q8_0 = 8  # ggml_type enum: F32=0, F16=1, Q4_0=2, Q4_1=3, Q5_0=6, Q5_1=7, Q8_0=8


def _build_token_pool(llm, n_min: int) -> list[int]:
    """Tokenize a long stub of text and return at least `n_min` tokens."""
    base = "The quick brown fox jumps over the lazy dog. " * 600
    toks = llm.tokenize(base.encode("utf-8"))
    while len(toks) < n_min:
        toks = toks + toks
    return toks


def measure(name: str, model_path: str, n_ctx: int, **llama_kwargs) -> dict:
    """Load `model_path` with `llama_kwargs`, run pp/tg micro-benchmarks, return metrics."""
    from llama_cpp import Llama  # pyright: ignore[reportMissingImports]

    print(f"\n=== {name} ===")
    print(f"  flags: n_ctx={n_ctx}, {llama_kwargs}")

    t = time.perf_counter()
    llm = Llama(model_path=model_path, n_ctx=n_ctx, verbose=False, **llama_kwargs)
    load_s = time.perf_counter() - t
    print(f"  load    : {load_s:>6.2f}s")

    pool = _build_token_pool(llm, n_ctx)

    # Warmup — first eval triggers Metal kernel compile + page-in.
    llm.reset()
    llm.eval(pool[:32])
    _ = llm.sample()

    results: dict = {"name": name, "load_s": load_s, "flags": dict(llama_kwargs)}

    # Prefill: forward pass over N tokens, then sample one token to FORCE
    # Metal kernel sync. Without the sample, Llama.eval() returns after
    # submitting work to the Metal command queue but before the GPU is done —
    # the timing then captures submission latency (~ms) instead of compute
    # (~seconds), reporting wildly inflated t/s. Verified against llama-bench
    # (the canonical tool): without the sample we got 233 t/s on Qwen 32B,
    # llama-bench reported 55 t/s for the same flags. The sample below adds
    # ~20-200ms (one decoded token at this model's tg rate) which is negligible
    # vs. the seconds of prefill at 2048 tokens.
    for n_pp in (512, 2048):
        if n_pp > n_ctx:
            continue
        llm.reset()
        toks = pool[:n_pp]
        t = time.perf_counter()
        llm.eval(toks)
        _ = llm.sample()  # forces Metal sync; do not remove
        dt = time.perf_counter() - t
        tps = n_pp / dt
        results[f"pp{n_pp}_s"] = dt
        results[f"pp{n_pp}_tps"] = tps
        print(f"  pp{n_pp:<5}: {dt * 1000:>6.0f}ms  ({tps:>7.1f} t/s prefill)")

    # Decode: sample 64 tokens after a tiny prefill, time the loop.
    llm.reset()
    llm.eval(pool[:16])
    n_tg = 64
    t = time.perf_counter()
    for _ in range(n_tg):
        tok = llm.sample()
        llm.eval([tok])
    dt = time.perf_counter() - t
    tps = n_tg / dt
    results["tg_tps"] = tps
    print(f"  tg{n_tg:<5}: {dt * 1000:>6.0f}ms  ({tps:>7.1f} t/s decode)")

    del llm
    gc.collect()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Path to GGUF model file.")
    parser.add_argument("--n-ctx", type=int, default=4096, help="Context window for the bench.")
    args = parser.parse_args()

    model_path = str(Path(args.model).expanduser())
    print(f"Model: {model_path}\nn_ctx: {args.n_ctx}")

    configs: list[tuple[str, dict]] = [
        # Baseline mirrors tutai.llm._LocalBackend.load — only n_gpu_layers is set.
        ("baseline (prod, no extra flags)", dict(n_gpu_layers=-1)),
        ("+ flash_attn", dict(n_gpu_layers=-1, flash_attn=True)),
        (
            "+ batch 2048 / ubatch 2048",
            dict(n_gpu_layers=-1, flash_attn=True, n_batch=2048, n_ubatch=2048),
        ),
        (
            "+ KV q8_0 (full report set)",
            dict(
                n_gpu_layers=-1,
                flash_attn=True,
                n_batch=2048,
                n_ubatch=2048,
                type_k=GGML_TYPE_Q8_0,
                type_v=GGML_TYPE_Q8_0,
            ),
        ),
    ]

    results: list[dict] = []
    for name, kw in configs:
        try:
            results.append(measure(name, model_path, args.n_ctx, **kw))
        except Exception as exc:
            print(f"  FAILED: {exc}")
            results.append({"name": name, "error": str(exc)})

    print("\n" + "=" * 78)
    header = f"{'config':38s} {'pp512':>10s} {'pp2048':>10s} {'tg64':>10s}"
    print(header)
    print("=" * 78)
    for r in results:
        if "error" in r:
            print(f"{r['name']:38s}  FAILED: {r['error'][:30]}")
            continue
        pp512 = f"{r.get('pp512_tps', 0):>9.1f}/s"
        pp2048 = f"{r.get('pp2048_tps', 0):>9.1f}/s"
        tg = f"{r.get('tg_tps', 0):>9.1f}/s"
        print(f"{r['name']:38s} {pp512:>10s} {pp2048:>10s} {tg:>10s}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
