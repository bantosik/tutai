"""Warm-cache paired-call benchmark — compares llama-server (with --cache-reuse)
vs oMLX (auto prefix-cache) on the actual production INTENT_SYSTEM_PROMPT.

Methodology:
  1. Pre-warmup tiny call (gets the model loaded if it wasn't).
  2. Cold call: long system prompt + unique user msg. Run-scoped salt
     prepended to system prompt invalidates any prefix from prior runs of
     this script — so the cold call really pays a full prefill.
  3. Warm calls: SAME salted system prompt, varying user msg. The shared
     long prefix should hit the prefix cache; only the small user message
     suffix needs fresh prefill.

The wall-clock gap between cold and warm IS the warm-cache benefit. We do
not need backend-specific cache-stat fields — they're nice-to-have, not
load-bearing for the comparison.

Auth: oMLX URL+key from ~/.omlx/settings.json. llama-server has no auth.

Usage:
    uv run python scripts/bench_warm_cache.py
    uv run python scripts/bench_warm_cache.py --n-warm 5
"""

from __future__ import annotations

import argparse
import json
import random
import string
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from localai.cli_intent import INTENT_SYSTEM_PROMPT  # noqa: E402

OMLX_SETTINGS = Path("~/.omlx/settings.json").expanduser()
LLAMA_SERVER_URL = "http://127.0.0.1:8080"
LLAMA_SERVER_MODEL = "Qwen2.5-32B-Instruct-Q4_K_M.gguf"
OMLX_MODEL = "Qwen2.5-32B-Instruct-4bit"


def _omlx_endpoint() -> tuple[str, str]:
    s = json.loads(OMLX_SETTINGS.read_text())
    server = s.get("server") or {}
    auth = s.get("auth") or {}
    url = f"http://{server.get('host', '127.0.0.1')}:{server.get('port', 5555)}"
    api_key = (auth.get("api_key") or "").strip()
    return url, api_key


def _salt(n: int = 24) -> str:
    return "".join(random.choices(string.ascii_letters + string.digits, k=n))


def _user_msg(idx: str) -> str:
    return f"Test query {idx}: {_salt()}"


def _call(
    client: httpx.Client,
    url: str,
    headers: dict,
    model: str,
    system: str,
    user: str,
    max_tokens: int = 64,
) -> dict:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    t = time.perf_counter()
    r = client.post(f"{url}/v1/chat/completions", json=body, headers=headers, timeout=600)
    dt = time.perf_counter() - t
    r.raise_for_status()
    j = r.json()
    usage = j.get("usage") or {}
    # Try several common fields backends use to report cache stats.
    cached = 0
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens", 0))
    return {
        "wall_s": dt,
        "prompt_tok": int(usage.get("prompt_tokens", 0)),
        "completion_tok": int(usage.get("completion_tokens", 0)),
        "cached_tok": cached,
        "timings": j.get("timings"),
    }


def _fmt(call: dict) -> str:
    cache_hint = ""
    if call.get("cached_tok"):
        cache_hint = f" cached={call['cached_tok']}"
    elif call.get("timings") and isinstance(call["timings"], dict):
        # llama-server style: prompt_n is what was actually prefilled;
        # if it's much less than prompt_tok, cache reuse fired.
        pn = call["timings"].get("prompt_n")
        if pn is not None:
            cache_hint = f" prompt_n={pn}"
    return (
        f"wall={call['wall_s']:>6.2f}s "
        f"in={call['prompt_tok']:>5d} "
        f"out={call['completion_tok']:>3d}"
        f"{cache_hint}"
    )


def bench(label: str, url: str, headers: dict, model: str, system_prompt: str, n_warm: int) -> dict:
    print(f"\n=== {label} ===")
    print(f"  endpoint: {url}, model: {model}")
    client = httpx.Client()

    print("  pre-warmup (load model if cold) ...", flush=True)
    _call(client, url, headers, model, "Hi.", "Hi.", max_tokens=4)

    salted_system = f"// Run-{_salt(8)}\n{system_prompt}"

    print("  cold call (full prefill) ...", flush=True)
    cold = _call(client, url, headers, model, salted_system, _user_msg("cold"), max_tokens=64)
    print(f"    cold     : {_fmt(cold)}")

    warms = []
    for i in range(n_warm):
        w = _call(client, url, headers, model, salted_system, _user_msg(f"w{i}"), max_tokens=64)
        print(f"    warm[{i}]  : {_fmt(w)}")
        warms.append(w)

    return {"label": label, "cold": cold, "warm": warms}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n-warm", type=int, default=3)
    parser.add_argument("--skip-llama-server", action="store_true")
    parser.add_argument("--skip-omlx", action="store_true")
    args = parser.parse_args()

    print(f"INTENT_SYSTEM_PROMPT length: {len(INTENT_SYSTEM_PROMPT)} chars")

    results: list[dict] = []

    if not args.skip_llama_server:
        results.append(
            bench(
                "llama-server (Qwen 32B Q4_K_M, -fa -b -ub 2048 -KV q8_0 --cache-reuse 256)",
                url=LLAMA_SERVER_URL,
                headers={"Content-Type": "application/json"},
                model=LLAMA_SERVER_MODEL,
                system_prompt=INTENT_SYSTEM_PROMPT,
                n_warm=args.n_warm,
            )
        )

    if not args.skip_omlx:
        omlx_url, omlx_key = _omlx_endpoint()
        results.append(
            bench(
                "oMLX (Qwen 32B 4-bit, auto prefix-cache)",
                url=omlx_url,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {omlx_key}"},
                model=OMLX_MODEL,
                system_prompt=INTENT_SYSTEM_PROMPT,
                n_warm=args.n_warm,
            )
        )

    print("\n" + "=" * 88)
    print(f"{'backend':56s} {'cold':>9s} {'warm avg':>10s} {'speedup':>10s}")
    print("=" * 88)
    for r in results:
        cold_s = r["cold"]["wall_s"]
        warm_calls = r["warm"]
        warm_avg = sum(w["wall_s"] for w in warm_calls) / len(warm_calls) if warm_calls else 0.0
        speedup = cold_s / warm_avg if warm_avg > 0 else 0.0
        print(f"{r['label'][:56]:56s} {cold_s:>8.2f}s {warm_avg:>9.2f}s {speedup:>9.2f}x")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
