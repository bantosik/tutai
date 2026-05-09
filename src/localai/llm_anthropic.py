"""Anthropic Messages API adapter — `backend: haiku` route for skills.

Parallel to [llm_remote.py](src/localai/llm_remote.py) (which talks to a
local OpenAI-compatible server), this module talks to Anthropic's native
Messages API. We keep them split rather than wedging Haiku into the
OpenAI path because:
  - Auth is different (`x-api-key` header vs `Authorization: Bearer`)
  - Body schema is different (top-level `system`, `content` blocks)
  - Error envelope is different
  - Anthropic's OpenAI-compatibility shim is beta and lossy on some fields

Configuration resolution chain (most-specific first):

    1. Env var LOCALAI_ANTHROPIC_KEY (project-scoped — set this if you
       want LocalAI to use a different key than other tools on the same
       machine that read ANTHROPIC_API_KEY).
    2. Env var ANTHROPIC_API_KEY (canonical — what the official SDK reads).
    3. ModelConfig.anthropic_api_key.

If none resolve, `call_anthropic` raises with a clear message pointing at
the env vars + plist injection (LaunchAgent doesn't inherit shell env).

Token counts (input + output) get logged to stderr per call so the user
can eyeball cost over time without us pinning a price table here (rates
change; user can multiply).
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass

import httpx

from localai.config import ModelConfig


_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)


def _log(msg: str) -> None:
    print(f"[anthropic] {msg}", file=sys.stderr, flush=True)


@dataclass(frozen=True)
class AnthropicEndpoint:
    api_key: str
    source: str  # "env-localai" | "env-anthropic" | "config" — for diagnostics


class AnthropicKeyMissing(RuntimeError):
    """Raised when no Anthropic API key resolves. Distinct from generic
    RuntimeError so the server can return a 503 with a clear actionable
    message instead of a 500 traceback."""


def resolve_anthropic_key(config: ModelConfig) -> AnthropicEndpoint:
    """Read API key from env (LOCALAI_ANTHROPIC_KEY → ANTHROPIC_API_KEY)
    or config field. First non-empty wins."""
    key = os.environ.get("LOCALAI_ANTHROPIC_KEY", "").strip()
    if key:
        return AnthropicEndpoint(api_key=key, source="env-localai")
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return AnthropicEndpoint(api_key=key, source="env-anthropic")
    key = (config.anthropic_api_key or "").strip()
    if key:
        return AnthropicEndpoint(api_key=key, source="config")
    raise AnthropicKeyMissing(
        "No Anthropic API key resolved. Set LOCALAI_ANTHROPIC_KEY or "
        "ANTHROPIC_API_KEY in your environment, or models.anthropic_api_key "
        "in config.yaml. For LaunchAgent (production), inject it via the "
        "EnvironmentVariables block in ~/Library/LaunchAgents/com.localai.server.plist."
    )


async def call_anthropic(
    *,
    config: ModelConfig,
    prompt: str,
    system: str | None,
    model: str,
    max_tokens: int,
    temperature: float,
) -> str:
    """Send a single message turn to Anthropic Messages API. Returns the
    concatenated text from response content blocks. Raises on HTTP errors
    (caller should map to HTTP 502 / 503 with the upstream message)."""
    ep = resolve_anthropic_key(config)
    headers = {
        "x-api-key": ep.api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
        "Content-Type": "application/json",
    }
    body: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        body["system"] = system

    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as c:
        r = await c.post(_ANTHROPIC_URL, json=body, headers=headers)
        if r.status_code >= 400:
            # Surface the upstream error message so misconfig (bad key, bad
            # model id, rate limit) is obvious in localai-server.err.log.
            raise RuntimeError(f"Anthropic {r.status_code}: {r.text[:500]}")
        data = r.json()
    elapsed = time.perf_counter() - t0

    content_blocks = data.get("content") or []
    text = "".join(b.get("text", "") for b in content_blocks if b.get("type") == "text")

    usage = data.get("usage") or {}
    in_tok = usage.get("input_tokens", "?")
    out_tok = usage.get("output_tokens", "?")
    cache_read = usage.get("cache_read_input_tokens")
    cache_write = usage.get("cache_creation_input_tokens")
    cache_bits = ""
    if cache_read or cache_write:
        cache_bits = f" cache_read={cache_read or 0} cache_write={cache_write or 0}"
    stop = data.get("stop_reason", "?")
    _log(
        f"call model={model} {elapsed:.3f}s "
        f"in_tok={in_tok} out_tok={out_tok}{cache_bits} stop={stop} key_src={ep.source}"
    )
    return text
