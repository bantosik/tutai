"""Remote LLM backend: delegate inference to an OpenAI-compatible HTTP server.

The current project default is llama.cpp's `llama-server` running locally
on port 8080, started with `--cache-reuse 256` so the long /intent system
prompt is reused across calls instead of re-prefilled from zero. Earlier
the same role was filled by [oMLX](https://github.com/jundot/omlx) on port
5555; the auto-discovery step (3 below) keeps that path warm in case of
rollback. Any OpenAI-compatible server (vLLM, TGI, LM Studio) works in
principle — only `/v1/models` and `/v1/chat/completions` are used.

Configuration resolution chain (most-specific first):

    1. Environment variables — highest priority, intended for plist injection:
       - LOCALAI_LLM_URL       e.g. "http://127.0.0.1:8080"
       - LOCALAI_LLM_API_KEY   bearer token (llama-server: typically empty)
       - LOCALAI_LLM_MODEL     model identifier sent in the `model` field

    2. Explicit ModelConfig fields:
       - llm_remote_url        (current project default: http://127.0.0.1:8080)
       - llm_remote_api_key
       - llm_remote_model      (current project default: GGUF filename)

    3. Auto-discovery fallback for a local oMLX install at
       `~/.omlx/settings.json`: only triggers when no URL was set in (1) or
       (2). Reads `server.host`, `server.port`, `auth.api_key`. If the model
       name wasn't pinned anywhere, queries `/v1/models` and picks the first
       one. Kept for users who haven't migrated off oMLX.

If after all of the above the URL is still empty, RemoteBackend.load() raises
with a clear message pointing to the relevant env vars / config / oMLX path.

The auth model is "Authorization: Bearer <api_key>" (OpenAI convention).
For llama-server we typically send no Authorization header (no `--api-key`
flag on the server). oMLX's `auth.skip_api_key_verification: true` has the
same effect on its side.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from localai.config import ModelConfig
from localai.timing import _emit, measure


_OMLX_SETTINGS_PATH = Path("~/.omlx/settings.json").expanduser()
_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=600.0, write=30.0, pool=5.0)

# Qwen3-family chat templates think unless told not to, and no caller here
# wants it: a `choice` classifier capped at 16 tokens spends the whole budget
# reasoning, and a 140-token answer became 1262 tokens and 40s. Sent on
# every request; a template that never reads the flag (gemma) ignores it.
NO_THINKING = {"enable_thinking": False}


def strip_chat_end_tokens(s: str) -> str:
    """Constrained decoding (oMLX `choice`) stops on the chosen label, but
    some models (gemma especially) still emit a chat-end marker like `<eos>`
    immediately after. Strip the known set so the matched label compares
    cleanly. Shared by the server's /intent_fast path and the dispatcher's
    LLM app selection."""
    out = s.strip()
    for tok in ("<eos>", "<|im_end|>", "<|endoftext|>", "<end_of_turn>", "<bos>"):
        out = out.replace(tok, "")
    return out.strip()


@dataclass(frozen=True)
class RemoteEndpoint:
    """Resolved remote LLM endpoint. `model` may be empty if it should be
    discovered from `/v1/models` at load() time."""

    url: str
    # repr=False so the secret cannot ride along into a log. Nothing logs the
    # whole endpoint today, but the agents' logs live in world-readable /tmp,
    # are never rotated, and localai-logscan prints what it finds there — one
    # stray `logger.exception("endpoint=%s", ep)` would be enough. The field
    # is still a normal attribute; only its repr is redacted.
    api_key: str = field(repr=False, default="")
    model: str = ""
    source: str = ""  # "env" | "config" | "omlx-auto" | "mixed" — diagnostics

    @property
    def chat_url(self) -> str:
        # Trim trailing slash, then suffix /v1/chat/completions if not already there.
        base = self.url.rstrip("/")
        if base.endswith("/v1/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    @property
    def models_url(self) -> str:
        base = self.url.rstrip("/")
        if base.endswith("/v1"):
            return base + "/models"
        return base + "/v1/models"


def _read_omlx_settings() -> dict | None:
    """Best-effort read of oMLX's settings.json. Returns None on any failure
    so callers can fall through cleanly."""
    if not _OMLX_SETTINGS_PATH.exists():
        return None
    try:
        return json.loads(_OMLX_SETTINGS_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def resolve_llm_backend(config: ModelConfig) -> RemoteEndpoint:
    """Combine env vars + ModelConfig + oMLX auto-discovery into a RemoteEndpoint.

    Each field is resolved independently — you can pin URL via env var while
    leaving api_key to be auto-discovered. The `source` field annotates the
    final precedence chain for the timing log.
    """
    sources: list[str] = []

    url = os.environ.get("LOCALAI_LLM_URL", "").strip()
    if url:
        sources.append("url=env")
    elif config.llm_remote_url:
        url = config.llm_remote_url.strip()
        sources.append("url=config")

    api_key = os.environ.get("LOCALAI_LLM_API_KEY", "").strip()
    if api_key:
        sources.append("key=env")
    elif config.llm_remote_api_key:
        api_key = config.llm_remote_api_key.strip()
        sources.append("key=config")

    model = os.environ.get("LOCALAI_LLM_MODEL", "").strip()
    if model:
        sources.append("model=env")
    elif config.llm_remote_model:
        model = config.llm_remote_model.strip()
        sources.append("model=config")

    # Auto-discover from oMLX settings.json — only when URL is still unknown.
    # If URL was set explicitly (env or config), we're talking to a non-oMLX
    # server and pulling oMLX's bearer token would be cargo-culty (it would
    # be sent to llama-server / vLLM / etc. which silently ignores it, but
    # leaks oMLX-specific config into a generic backend).
    if not url:
        omlx = _read_omlx_settings()
        if omlx is not None:
            server = omlx.get("server") or {}
            auth = omlx.get("auth") or {}
            host = server.get("host", "127.0.0.1")
            port = server.get("port")
            if port:
                url = f"http://{host}:{port}"
                sources.append("url=omlx-auto")
            if not api_key and not auth.get("skip_api_key_verification", False):
                api_key = (auth.get("api_key") or "").strip()
                if api_key:
                    sources.append("key=omlx-auto")

    if not url:
        raise RuntimeError(
            "Remote LLM backend selected but no URL resolved. "
            "Set LOCALAI_LLM_URL env var, models.llm_remote_url in config, "
            f"or install oMLX so {_OMLX_SETTINGS_PATH} exists."
        )

    source = ", ".join(sources) if sources else "unknown"
    return RemoteEndpoint(url=url, api_key=api_key, model=model, source=source)


class _RemoteBackend:
    """OpenAI-compatible HTTP delegation. Same surface as `_LocalBackend`."""

    name = "remote"

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._endpoint: RemoteEndpoint | None = None
        self._client: httpx.Client | None = None
        self._loaded = False

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._endpoint and self._endpoint.api_key:
            h["Authorization"] = f"Bearer {self._endpoint.api_key}"
        return h

    def load(self) -> None:
        """Resolve endpoint, open a persistent httpx.Client, hit /v1/models
        as a healthcheck. If model name was left unspecified, pick the first
        one the server reports."""
        with measure("llm.load", backend=self.name) as m:
            self._endpoint = resolve_llm_backend(self._config)
            self._client = httpx.Client(timeout=_DEFAULT_TIMEOUT, headers=self._headers())

            r = self._client.get(self._endpoint.models_url)
            r.raise_for_status()
            payload = r.json()
            available = [item.get("id") for item in payload.get("data", []) if item.get("id")]

            if not self._endpoint.model:
                if not available:
                    raise RuntimeError(
                        f"Remote LLM at {self._endpoint.url} reports no models. "
                        f"Check that the server has at least one model loaded "
                        f"(llama-server: pass `-m <gguf-path>`; oMLX: drop the "
                        f"weights into one of `model.model_dirs`)."
                    )
                self._endpoint = RemoteEndpoint(
                    url=self._endpoint.url,
                    api_key=self._endpoint.api_key,
                    model=available[0],
                    source=self._endpoint.source + ", model=auto-pick",
                )

            self._loaded = True
            m["url"] = self._endpoint.url
            m["model"] = self._endpoint.model
            m["source"] = self._endpoint.source
            m["available"] = len(available)

    def _post_chat(self, messages: list[dict], max_tokens: int, temperature: float, stream: bool):
        assert self._client is not None and self._endpoint is not None
        body = {
            "model": self._endpoint.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
            "chat_template_kwargs": NO_THINKING,
        }
        return self._client.post(self._endpoint.chat_url, json=body, timeout=_DEFAULT_TIMEOUT)

    @staticmethod
    def _build_messages(prompt: str, system: str) -> list[dict]:
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return messages

    def generate(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> str:
        if not self._loaded:
            raise RuntimeError("Remote LLM backend not loaded. Call load() first.")
        with measure("llm.generate", backend=self.name) as m:
            r = self._post_chat(
                self._build_messages(prompt, system),
                max_tokens=max_tokens, temperature=temperature, stream=False,
            )
            r.raise_for_status()
            data = r.json()
            usage = data.get("usage") or {}
            m["in_tok"] = usage.get("prompt_tokens", "?")
            m["out_tok"] = usage.get("completion_tokens", "?")
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            if cached is not None:
                m["cached_tok"] = cached
            return data["choices"][0]["message"]["content"]

    def generate_stream(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        if not self._loaded:
            raise RuntimeError("Remote LLM backend not loaded. Call load() first.")
        # Use SSE: server emits `data: {...}\n\n` chunks; final `data: [DONE]`.
        assert self._client is not None and self._endpoint is not None
        body = {
            "model": self._endpoint.model,
            "messages": self._build_messages(prompt, system),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "chat_template_kwargs": NO_THINKING,
        }
        t0 = time.perf_counter()
        first_token_at: float | None = None
        out_tokens = 0
        try:
            with self._client.stream(
                "POST", self._endpoint.chat_url, json=body, timeout=_DEFAULT_TIMEOUT,
            ) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    delta = (chunk.get("choices") or [{}])[0].get("delta", {})
                    content = delta.get("content") or ""
                    if content:
                        if first_token_at is None:
                            first_token_at = time.perf_counter() - t0
                        out_tokens += 1
                        yield content
        finally:
            elapsed = time.perf_counter() - t0
            ttft = f"{first_token_at:.3f}s" if first_token_at is not None else "n/a"
            tps = f"{out_tokens / elapsed:.1f}" if elapsed > 0 else "?"
            _emit(
                f"[timing] llm.stream {elapsed:.3f}s "
                f"out_tok={out_tokens} ttft={ttft} tok/s={tps} backend=remote"
            )

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
