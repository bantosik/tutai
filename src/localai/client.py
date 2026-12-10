"""Thin HTTP client to talk to localai-server.

CLIs use it transparently when LOCALAI_SERVER env var (or --server flag) is set.
Falls back to in-process model loading otherwise.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx


DEFAULT_TIMEOUT = 600.0  # generous — first cold call loads a model


def get_server_url() -> str | None:
    """Return server URL from env var, or None to use in-process models."""
    return os.environ.get("LOCALAI_SERVER") or None


def _client(url: str) -> httpx.Client:
    return httpx.Client(base_url=url, timeout=DEFAULT_TIMEOUT)


def health(url: str) -> dict[str, Any]:
    with _client(url) as c:
        r = c.get("/health")
        r.raise_for_status()
        return r.json()


def transcribe(
    url: str,
    audio_path: str | Path,
    language: str | None = None,
    model: str | None = None,
    backend: str | None = None,
) -> str:
    """Send audio to /transcribe. Optional `model` and `backend` overrides
    let the caller pick a specific (backend, model) variant per request —
    the server keeps each variant loaded once and reuses it on subsequent
    calls, so different Shortcuts can have different defaults without
    reloading."""
    with _client(url) as c, open(audio_path, "rb") as f:
        files = {"audio": (Path(audio_path).name, f, "application/octet-stream")}
        data: dict[str, Any] = {}
        if language:
            data["language"] = language
        if model:
            data["model"] = model
        if backend:
            data["backend"] = backend
        r = c.post("/transcribe", files=files, data=data)
        r.raise_for_status()
        return r.json()["text"]


def ocr(url: str, image_path: str | Path, languages: list[str] | None = None, fast: bool = False) -> dict[str, Any]:
    with _client(url) as c, open(image_path, "rb") as f:
        files = {"image": (Path(image_path).name, f, "application/octet-stream")}
        data: dict[str, Any] = {"fast": fast}
        if languages:
            data["languages"] = ",".join(languages)
        r = c.post("/ocr", files=files, data=data)
        r.raise_for_status()
        return r.json()


def llm(
    url: str, prompt: str, system: str | None = None, max_tokens: int = 512,
    temperature: float = 0.7, model: str | None = None, backend: str | None = None,
) -> str:
    """Call /llm. `model`, when set, picks a non-default model id on the
    server side. `backend`, when "haiku", routes the call to Anthropic's
    Messages API instead of the local OpenAI-compatible server. Both come
    from the skill's frontmatter (`backend:` field) via
    pipeline._resolve_skill_backend."""
    with _client(url) as c:
        body: dict[str, Any] = {
            "prompt": prompt, "max_tokens": max_tokens, "temperature": temperature,
        }
        if system:
            body["system"] = system
        if model:
            body["model"] = model
        if backend:
            body["backend"] = backend
        r = c.post("/llm", json=body)
        r.raise_for_status()
        return r.json()["text"]


def intent(url: str, text: str, system: str | None = None) -> dict[str, Any]:
    with _client(url) as c:
        body: dict[str, Any] = {"text": text}
        if system:
            body["system"] = system
        r = c.post("/intent", json=body)
        r.raise_for_status()
        return r.json()


def intent_fast(url: str, text: str) -> dict[str, Any]:
    """Two-stage intent via small model + structured outputs. Server-side
    falls back to the regular /intent (32B) if the fast path fails or the
    classified intent is in the "complex" set."""
    with _client(url) as c:
        r = c.post("/intent_fast", json={"text": text})
        r.raise_for_status()
        return r.json()


def apps_select(url: str, spoken: str) -> dict[str, Any]:
    """Resolve a spoken app name via the server's hybrid selector
    (embedding head, gemma fallback). Short timeout: the server holds the
    model warm, and a stalled call should degrade to the local path rather
    than leave someone waiting for an app to open."""
    with httpx.Client(base_url=url, timeout=20.0) as c:
        r = c.post("/apps/select", json={"spoken": spoken})
        r.raise_for_status()
        return r.json()


def status(url: str) -> dict[str, Any]:
    """System status snapshot (see localai.status.snapshot). Used by the
    menu bar to badge the Inbox row and report pipeline trouble."""
    with _client(url) as c:
        r = c.get("/status")
        r.raise_for_status()
        return r.json()


def inbox_add(
    url: str, *, skill: str, snippet: str, transcript: str, response: str,
    uid: int | None = None,
) -> dict[str, Any]:
    """Queue an LLM-skill result in the server-side inbox (`output: inbox`).
    The server owns inbox.jsonl; the menu app never writes it directly."""
    with _client(url) as c:
        body: dict[str, Any] = {
            "skill": skill, "snippet": snippet,
            "transcript": transcript, "response": response,
        }
        if uid is not None:
            body["uid"] = uid
        r = c.post("/inbox/add", json=body)
        r.raise_for_status()
        return r.json()


def skill_classify(url: str, text: str) -> dict[str, Any]:
    """Classify the user's command into a loaded skill name (or 'none').

    Returns `{"name": "<skill>" | "none", "reason"?: "..."}`. On 'none'
    the caller should fall through to /intent_fast for legacy intent
    handling. Errors degrade to 'none' with a `reason` field — never
    raises (network/server problems shouldn't block voice dispatch).
    """
    try:
        with _client(url) as c:
            r = c.post("/skills/classify", json={"text": text})
            r.raise_for_status()
            return r.json()
    except Exception as exc:
        return {"name": "none", "reason": f"client error: {exc}"}


def tts_to_bytes(url: str, text: str) -> bytes:
    """Return WAV bytes for the synthesized audio."""
    with _client(url) as c:
        r = c.post("/tts", json={"text": text})
        r.raise_for_status()
        return r.content
