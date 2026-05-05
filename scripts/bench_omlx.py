"""oMLX HTTP benchmark — companion to scripts/bench_llama.py.

Hits the oMLX OpenAI-compatible /v1/chat/completions endpoint with controlled
prompts to measure prefill and decode rates for a chosen model. Designed to be
directly comparable to the numbers produced by `bench_llama.py`.

Methodology:
  - prefill: send an N-token prompt with `max_tokens=1`, time wall-clock.
              prefill_tps ≈ prompt_tokens / (wall - 1*decode_per_tok)
              We approximate by reporting prompt_tokens / wall, then refine.
  - decode:  send a short prompt with `max_tokens=64`, time wall-clock.
              decode_tps ≈ completion_tokens / (wall - small_prefill_s)

Cache-miss enforcement: each prompt starts with a unique random salt to defeat
oMLX's prefix-cache (which would otherwise return a "warm" cached_tok=N path
on the 2nd call and report misleadingly fast prefill).

Auth: reads URL + bearer token from ~/.omlx/settings.json (same path used by
[localai.llm_remote.resolve_llm_backend](src/localai/llm_remote.py)). API key
is never echoed to stdout or written to results.

Usage:
    uv run python scripts/bench_omlx.py
    uv run python scripts/bench_omlx.py --model Meta-Llama-3.1-8B-Instruct-4bit
"""

from __future__ import annotations

import argparse
import json
import random
import string
import time
from pathlib import Path

import httpx

OMLX_SETTINGS = Path("~/.omlx/settings.json").expanduser()
DEFAULT_MODEL = "Qwen2.5-32B-Instruct-4bit"


def _load_endpoint() -> tuple[str, str]:
    """Return (base_url, api_key) from oMLX settings."""
    s = json.loads(OMLX_SETTINGS.read_text())
    server = s.get("server") or {}
    auth = s.get("auth") or {}
    host = server.get("host", "127.0.0.1")
    port = server.get("port", 5555)
    url = f"http://{host}:{port}"
    api_key = (auth.get("api_key") or "").strip()
    return url, api_key


def _fresh_prompt(target_chars: int) -> str:
    """Random salted prompt to defeat oMLX prefix caching."""
    salt = "".join(random.choices(string.ascii_letters + string.digits, k=48))
    body = "The quick brown fox jumps over the lazy dog. " * 1000
    return (salt + " " + body)[:target_chars]


def _call(
    client: httpx.Client,
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    max_tokens: int,
) -> tuple[float, int, int]:
    """Return (wall_s, prompt_tokens, completion_tokens)."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    t = time.perf_counter()
    r = client.post(f"{url}/v1/chat/completions", json=body, headers=headers, timeout=600)
    dt = time.perf_counter() - t
    r.raise_for_status()
    j = r.json()
    usage = j.get("usage") or {}
    return dt, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))


def measure(model: str, name: str) -> dict:
    url, api_key = _load_endpoint()
    print(f"\n=== {name} ===")
    print(f"  endpoint: {url}, model: {model}")
    client = httpx.Client()

    # Warmup (loads weights if not loaded; result discarded)
    print("  warmup ...", flush=True)
    _call(client, url, api_key, model, _fresh_prompt(80), max_tokens=4)
    _call(client, url, api_key, model, _fresh_prompt(80), max_tokens=4)

    results: dict = {"name": name, "model": model}

    # Prefill at two sizes (max_tokens=1 to isolate prefill).
    # ~4-5 chars per token for Qwen tokenizer on English filler.
    for label, target_chars in (("pp512", 2400), ("pp2048", 9600)):
        prompt = _fresh_prompt(target_chars)
        dt, n_in, n_out = _call(client, url, api_key, model, prompt, max_tokens=1)
        tps = n_in / dt
        results[f"{label}_in_tok"] = n_in
        results[f"{label}_wall_s"] = dt
        results[f"{label}_tps_naive"] = tps
        print(f"  {label} ({n_in}t in): {dt * 1000:>7.0f}ms  ({tps:>7.1f} t/s prefill, +1 dec noise)")

    # Decode (max_tokens=64, tiny seed prompt to keep prefill negligible).
    seed = _fresh_prompt(80)
    dt, n_in, n_out = _call(client, url, api_key, model, seed, max_tokens=64)
    results["tg_in_tok"] = n_in
    results["tg_out_tok"] = n_out
    results["tg_wall_s"] = dt
    results["tg_tps_naive"] = n_out / dt
    print(f"  tg64 (seed {n_in}t): {dt * 1000:>7.0f}ms  ({n_out}t out, naive {n_out / dt:.1f} t/s)")

    # Refine: subtract estimated prefill from decode wall.
    pp_rate = results.get("pp512_tps_naive") or results.get("pp2048_tps_naive")
    if pp_rate:
        prefill_est_s = results["tg_in_tok"] / pp_rate
        decode_only_s = max(results["tg_wall_s"] - prefill_est_s, 1e-3)
        results["tg_decode_only_tps"] = results["tg_out_tok"] / decode_only_s
        print(
            f"  decode (refined, prefill~{prefill_est_s * 1000:.0f}ms subtracted): "
            f"{results['tg_decode_only_tps']:>7.1f} t/s"
        )
        # Also refine the prefill numbers by subtracting one decode token.
        decode_per_tok_s = 1.0 / results["tg_decode_only_tps"]
        for label in ("pp512", "pp2048"):
            wall = results[f"{label}_wall_s"]
            n_in = results[f"{label}_in_tok"]
            refined_s = max(wall - decode_per_tok_s, 1e-3)
            results[f"{label}_tps_refined"] = n_in / refined_s

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--name", default=None, help="Display name for results")
    args = parser.parse_args()
    name = args.name or f"oMLX ({args.model})"

    r = measure(args.model, name)

    print("\n" + "=" * 78)
    print(f"{'metric':28s} {'value':>20s}")
    print("=" * 78)
    for k in ("pp512_in_tok", "pp512_wall_s", "pp512_tps_naive", "pp512_tps_refined",
              "pp2048_in_tok", "pp2048_wall_s", "pp2048_tps_naive", "pp2048_tps_refined",
              "tg_in_tok", "tg_out_tok", "tg_wall_s", "tg_tps_naive", "tg_decode_only_tps"):
        if k in r:
            v = r[k]
            v_str = f"{v:.3f}" if isinstance(v, float) else str(v)
            print(f"{k:28s} {v_str:>20s}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
