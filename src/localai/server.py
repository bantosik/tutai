"""LocalAI model server — keeps models warm, exposes them over HTTP.

All endpoints accept JSON or multipart depending on payload type. Models
load lazily on first use of each endpoint and stay in memory afterwards.

Endpoints:
    GET  /health              — liveness + which models are loaded
    GET  /models              — config snapshot
    POST /transcribe          — multipart {audio: file}, optional {language}
    POST /ocr                 — multipart {image: file}, optional {languages: csv}
    POST /llm                 — JSON {prompt, system?, max_tokens?, temperature?}
    POST /intent              — JSON {text}
    POST /apps/select         — JSON {spoken}, spoken app name → installed app
    POST /tts                 — JSON {text}, returns audio/wav

Run with:  uvicorn localai.server:app --host 127.0.0.1 --port 8765
or:        localai-server
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from localai.app_select import AppSelector, installed_apps, onnx_encoder, resolve_embedder
from localai.cli_intent import INTENT_SYSTEM_PROMPT
from localai.config import AppConfig, load_config
from localai.datalog import DataLogger
from localai.intent_prompts import (
    ALL_INTENT_LABELS,
    CLASSIFIER_SYSTEM,
    PARAMS_SYSTEM_TEMPLATE,
    SIMPLE_INTENTS,
    stage_b_schema,
)
from localai.llm import LLMInference
from localai.llm_remote import NO_THINKING, resolve_llm_backend, strip_chat_end_tokens as _strip_chat_end_tokens
from localai.ocr import recognize_text
from localai.stt import SpeechToText
from localai.timing import _emit, measure
from localai.tts import TextToSpeech

logger = logging.getLogger("localai.server")


# ─── Lazily-loaded model singletons ──────────────────────────────────────

class _Models:
    """Lazily-loaded model singletons.

    STT is keyed by (backend, model) so different requests can ask for
    different variants — each is loaded once and cached. LLM and TTS are
    single-slot (changing them mid-flight isn't a use case we support).
    Each loaded instance gets its own lock, so two requests against the
    same variant serialize but two requests against different variants
    can overlap."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        # STT variants — key (backend, model)
        self._stt_variants: dict[tuple[str, str], SpeechToText] = {}
        self._stt_locks: dict[tuple[str, str], threading.Lock] = {}
        self._stt_dict_lock = threading.Lock()
        # LLM and TTS still single-slot
        self._llm: LLMInference | None = None
        self._tts: TextToSpeech | None = None
        self._llm_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._llm_load_lock = threading.Lock()
        self._tts_load_lock = threading.Lock()
        # Read-only access to the data-log files. Menu app writes events
        # (capture/stt/intent/dispatch); server only reads them and writes
        # to the separate annotations.jsonl, so no cross-process locking
        # is needed. Always create a real DataLogger when data_logging.dir
        # exists — the /annotate UI should work even if data_logging
        # itself is "disabled" (means menu app isn't logging *new* events,
        # but old ones can still be reviewed).
        self.datalog = DataLogger(
            base_dir=config.data_logging.dir,
            save_audio=False,  # server doesn't capture audio itself
            retention_days=0,  # don't prune from server side
        )
        # Background-skill result queue (skills with `output: inbox`).
        # Server is the single writer — the menu app POSTs /inbox/add.
        from localai.inbox import InboxStore
        self.inbox = InboxStore(config.data_logging.dir)
        # Server-side skill registry — read-only mirror of what the menu
        # app loads. Used by `/skills` (annotator dropdown) and
        # `/annotate/stats` (per-skill activation/miss counts). Same files,
        # same hot reload, separate instance — keeps client/server
        # decoupled.
        from localai.skills import SkillRegistry, vault_skill_dirs
        try:
            self.skills = SkillRegistry(
                watch=True, poll_s=2.0, vault_dirs=vault_skill_dirs()
            )
        except Exception:
            logger.exception("server-side SkillRegistry init failed")
            self.skills = None  # type: ignore[assignment]
        # Prompt-register machine, shared with the menu app through
        # ~/.local/share/localai/registers.json — RegisterFile reloads on
        # external change before every access, so no watcher is needed
        # here (the /registers UI polls /registers/state anyway). Drives
        # the /registers web console.
        # Workflow runs in flight. In-memory and process-local on purpose
        # — see runs.py: the durable record of a run is the stage entry
        # it writes, so a server that dies mid-run leaves an item that
        # reads as "not done", which is true.
        from localai.runs import RunRegistry
        self.runs = RunRegistry()
        from localai.registers import RegisterFile
        self.registers = RegisterFile()
        # %last for the web console — server-process-local by design
        # (transient, same as the menu app's own %last; the two are
        # intentionally separate: "the last result" belongs to the
        # surface that produced it).
        self.register_last = ""
        self.register_lock = threading.Lock()
        # Global command builder — one composition shared by every client
        # (web console + Stream Deck press the same state machine via
        # /registers/press). In-memory and ephemeral, like %last.
        from localai.composer import Composer
        self.composer = Composer()
        # open_app's hybrid selector (app_select.py). The encoder is 2.3GB
        # and loads in ~2.6s, so it is built once, lazily, and warmed in the
        # background at startup; until then — or for good, when the model
        # is absent — selection is gemma alone.
        self._app_selector: AppSelector | None = None
        self._app_selector_lock = threading.Lock()

    def _stt_lock_for(self, key: tuple[str, str]) -> threading.Lock:
        with self._stt_dict_lock:
            lock = self._stt_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._stt_locks[key] = lock
            return lock

    def get_stt(
        self, backend: str | None = None, model: str | None = None
    ) -> tuple[SpeechToText, threading.Lock]:
        """Return (instance, inference_lock) for a (backend, model) variant.
        Loads on first use. Falls back to config defaults when args are None."""
        backend = (backend or self.config.models.whisper_backend or "faster").lower()
        model = model or self.config.models.whisper_model
        key = (backend, model)
        lock = self._stt_lock_for(key)
        if key not in self._stt_variants:
            with lock:
                if key not in self._stt_variants:
                    logger.info(
                        "Loading Whisper variant backend=%s model=%s...", backend, model
                    )
                    cfg = replace(
                        self.config.models, whisper_backend=backend, whisper_model=model
                    )
                    s = SpeechToText(cfg)
                    s.load()
                    self._stt_variants[key] = s
                    logger.info("Whisper variant loaded: %s", key)
        return self._stt_variants[key], lock

    @property
    def llm(self) -> LLMInference:
        if self._llm is None:
            with self._llm_load_lock:
                if self._llm is None:
                    logger.info("Loading LLM (%s)...", self.config.models.llm_model)
                    l = LLMInference(self.config.models)
                    l.load()
                    self._llm = l
                    logger.info("LLM loaded.")
        return self._llm

    @property
    def tts(self) -> TextToSpeech:
        if self._tts is None:
            with self._tts_load_lock:
                if self._tts is None:
                    logger.info("Loading Piper TTS (%s)...", self.config.models.tts_model)
                    t = TextToSpeech(self.config.models)
                    t.load()
                    self._tts = t
                    logger.info("Piper loaded.")
        return self._tts

    @property
    def app_selector(self) -> AppSelector:
        if self._app_selector is None:
            with self._app_selector_lock:
                if self._app_selector is None:
                    spec = self.config.models.app_select_embedder
                    model_dir = resolve_embedder(spec)
                    encode = None
                    if model_dir is None:
                        logger.info("app_select: no embedder (%r); gemma alone", spec)
                    else:
                        with measure("app_select.load", model=str(model_dir)):
                            encode = onnx_encoder(model_dir)
                    self._app_selector = AppSelector(
                        encode, threshold=self.config.models.app_select_threshold
                    )
        return self._app_selector

    def status(self) -> dict[str, Any]:
        return {
            "whisper": [{"backend": k[0], "model": k[1]} for k in self._stt_variants],
            "llm": self._llm is not None,
            "tts": self._tts is not None,
            "app_selector": self._app_selector is not None,
        }


_models: _Models | None = None

# Single dedicated thread for ALL model load + inference work.
# Required by mlx-whisper: MLX maintains GPU streams per-thread, so a model
# loaded in thread A cannot run inference in thread B (raises
# "There is no Stream(gpu, N) in current thread"). Using a single-worker
# executor pins everything to one thread and keeps the stream consistent.
# Side effect: STT/LLM/TTS calls serialize. For single-user voice-assistant
# pipelines (stt → llm → tts) that's the natural ordering anyway.
_inference_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inference")


def _start_background(target, name: str) -> None:
    """A daemon thread for a startup warm-up (a seam for tests)."""
    threading.Thread(target=target, name=name, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: build the model holder, then warm what `server.preload`
    names in the background so /health responds immediately. Whatever is
    not preloaded loads lazily on first use. LLM and TTS are always lazy
    (they're bigger and not always needed)."""
    global _models
    config = load_config()
    _models = _Models(config)
    preload = {str(p).strip() for p in config.server.preload}
    logger.info(
        "LocalAI server ready (profile=%s). Preloading in background: %s",
        config.profile or "none", ", ".join(sorted(preload)) or "nothing",
    )

    def _eager_stt() -> None:
        try:
            _models.get_stt()  # uses config defaults; loads + emits stt.load timing
        except Exception:
            logger.exception("Eager-load Whisper failed; will retry on first request")

    # Submit on the same executor inference uses — keeps MLX's per-thread
    # GPU stream consistent between load and later transcribe calls.
    if "whisper" in preload:
        _inference_executor.submit(_eager_stt)

    models = _models

    def _eager_app_selector() -> None:
        try:
            with measure("app_select.warm"):
                models.app_selector.warm(list(installed_apps()))
        except Exception:
            logger.exception("Warming the app selector failed; will retry on first request")

    # Its own thread, not the inference executor: onnxruntime has no
    # per-thread stream to keep consistent, and parking a 3s load in the
    # single inference slot would delay the first transcription behind it.
    if "app_selector" in preload:
        _start_background(_eager_app_selector, "app-select-warm")

    yield
    logger.info("Shutting down.")
    _inference_executor.shutdown(wait=False)


app = FastAPI(title="LocalAI", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def timing_middleware(request: Request, call_next):
    """Time every request, log it, and surface the total in `X-Timing-Total`.
    Per-model timings (stt/llm/tts) are emitted separately by `localai.timing`.
    Use `_emit` (not `logger.info`) so the line lands on stderr too — uvicorn's
    default logging config doesn't attach a handler to `localai.server`."""
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - t0
    response.headers["X-Timing-Total"] = f"{elapsed:.3f}s"
    _emit(
        f"[timing] http {request.method} {request.url.path} "
        f"{elapsed:.3f}s status={response.status_code}"
    )
    return response


# ─── Helpers ──────────────────────────────────────────────────────────────

def _models_or_500() -> _Models:
    if _models is None:
        raise HTTPException(503, "Server still initializing")
    return _models


async def _run_in_thread(func, *args, **kwargs):
    """Offload blocking model calls to the dedicated inference thread.

    All model work (load + transcribe + generate + synthesize) goes through
    `_inference_executor` (max_workers=1) so MLX-backed Whisper sees a
    consistent per-thread GPU stream between load and inference.
    """
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        _inference_executor, lambda: func(*args, **kwargs)
    )


# ─── Endpoints ────────────────────────────────────────────────────────────

@app.get("/health")
def health() -> dict[str, Any]:
    m = _models_or_500()
    return {
        "ok": True,
        "loaded": m.status(),
        "config": {
            "whisper_model": m.config.models.whisper_model,
            "llm_model": m.config.models.llm_model,
            "tts_model": m.config.models.tts_model,
        },
    }


@app.get("/models")
def models() -> dict[str, Any]:
    m = _models_or_500()
    return {
        "loaded": m.status(),
        "whisper_model": m.config.models.whisper_model,
        "whisper_language": m.config.models.whisper_language,
        "llm_model": m.config.models.llm_model,
        "llm_n_gpu_layers": m.config.models.llm_n_gpu_layers,
        "tts_model": m.config.models.tts_model,
    }


@app.post("/transcribe")
async def transcribe(
    audio: UploadFile = File(...),
    language: str | None = Form(None),
    model: str | None = Form(None),
    backend: str | None = Form(None),
) -> dict[str, Any]:
    """Transcribe an audio upload.

    Optional `model` and `backend` form fields override the server's config
    defaults per-request. The server caches each (backend, model) variant
    after first use, so e.g. one Shortcut can use mlx+small (snappy commands)
    and another mlx+large-v3 (high quality) without paying for reloads.
    """
    m = _models_or_500()
    suffix = Path(audio.filename or "").suffix or ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await audio.read())
        tmp_path = tmp.name

    def _do() -> str:
        # IMPORTANT: get_stt() must run on the inference thread, not the
        # asyncio event-loop thread. mlx-whisper creates per-thread MLX
        # streams during model load; if load and inference happen on
        # different threads, inference crashes with
        # "There is no Stream(gpu, N) in current thread".
        stt, stt_lock = m.get_stt(backend=backend, model=model)
        with stt_lock:
            # Per-request language override on the underlying backend's config.
            # Each variant has its own config; we restore in finally so repeated
            # calls against the same variant don't leak language state.
            saved = stt._impl._config.whisper_language
            try:
                if language is not None:
                    stt._impl._config.whisper_language = language or None
                return stt.transcribe(tmp_path)
            finally:
                stt._impl._config.whisper_language = saved

    try:
        text = await _run_in_thread(_do)
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    return {"text": text}


@app.post("/ocr")
async def ocr(
    image: UploadFile = File(...),
    languages: str | None = Form(None),
    fast: bool = Form(False),
) -> dict[str, Any]:
    suffix = Path(image.filename or "").suffix or ".png"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await image.read())
        tmp_path = tmp.name

    lang_list = [s.strip() for s in languages.split(",")] if languages else None

    def _do():
        return recognize_text(tmp_path, languages=lang_list, fast=fast)

    try:
        blocks = await _run_in_thread(_do)
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    return {
        "text": "\n".join(b.text for b in blocks),
        "blocks": [
            {"text": b.text, "confidence": b.confidence, "bbox": list(b.bbox)}
            for b in blocks
        ],
    }


class LLMRequest(BaseModel):
    prompt: str
    system: str | None = None
    max_tokens: int = 512
    temperature: float = 0.7
    # Per-request model override. When set, the endpoint bypasses the cached
    # LLMInference (which is pinned to the server's `llm_remote_model`) and
    # POSTs directly to the OpenAI-compatible backend with this model id —
    # so a `kind: llm` skill marked `backend: gemma` runs on the small
    # model while default skills stay on the 32B. Empty/None = default.
    model: str | None = None
    # Per-request backend route. None / "" / "default" → existing path
    # (cached LLMInference or model-override over OpenAI-compatible local
    # server). "haiku" → Anthropic Messages API (cloud); requires
    # ANTHROPIC_API_KEY (or LOCALAI_ANTHROPIC_KEY) to be set in the server
    # process env or models.anthropic_api_key in config.yaml.
    backend: str | None = None


@app.post("/llm")
async def llm(req: LLMRequest) -> dict[str, Any]:
    m = _models_or_500()

    if req.backend == "haiku":
        # Cloud route — Anthropic Messages API. Skills opt in via
        # `backend: haiku` in frontmatter; pipeline maps that to req.backend
        # here. `req.model` carries the haiku-family model id (default
        # comes from config.models.llm_haiku_model).
        from localai.llm_anthropic import call_anthropic, AnthropicKeyMissing
        model_id = (req.model or "").strip() or m.config.models.llm_haiku_model
        try:
            with measure("llm.generate", backend="haiku", model=model_id) as mt:
                text = await call_anthropic(
                    config=m.config.models,
                    prompt=req.prompt,
                    system=req.system,
                    model=model_id,
                    max_tokens=req.max_tokens,
                    temperature=req.temperature,
                )
                mt["chars"] = len(text)
            return {"text": text}
        except AnthropicKeyMissing as exc:
            raise HTTPException(503, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, f"Anthropic call failed: {exc}") from exc

    if req.model:
        # Model override path — direct HTTP, no inference-thread hop. Same
        # backend resolution as /intent_fast so the skill picks up whatever
        # llama-server / oMLX is already serving.
        try:
            ep = resolve_llm_backend(m.config.models)
        except Exception as exc:
            raise HTTPException(503, f"backend resolution failed: {exc}") from exc
        messages: list[dict[str, str]] = []
        if req.system:
            messages.append({"role": "system", "content": req.system})
        messages.append({"role": "user", "content": req.prompt})
        headers = {"Content-Type": "application/json"}
        if ep.api_key:
            headers["Authorization"] = f"Bearer {ep.api_key}"
        body = {
            "model": req.model,
            "messages": messages,
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
            "chat_template_kwargs": NO_THINKING,
        }
        with measure("llm.generate", backend="remote", model=req.model) as mt:
            async with httpx.AsyncClient(timeout=120.0, headers=headers) as c:
                r = await c.post(f"{ep.url.rstrip('/')}/v1/chat/completions", json=body)
                r.raise_for_status()
                data = r.json()
            usage = data.get("usage") or {}
            mt["in_tok"] = usage.get("prompt_tokens", "?")
            mt["out_tok"] = usage.get("completion_tokens", "?")
        return {"text": data["choices"][0]["message"]["content"]}

    def _do() -> str:
        with m._llm_lock:
            return m.llm.generate(
                prompt=req.prompt,
                system_prompt=req.system or "",
                max_tokens=req.max_tokens,
                temperature=req.temperature,
            )

    text = await _run_in_thread(_do)
    return {"text": text}


class IntentRequest(BaseModel):
    text: str
    system: str | None = None  # override default intent system prompt


@app.post("/intent")
async def intent(req: IntentRequest) -> dict[str, Any]:
    m = _models_or_500()

    # Inject current date so the LLM resolves relative times correctly.
    # IMPORTANT: keep `system_prompt` static across calls and put the
    # changing date into the user message instead — that way prefix-cache
    # backends (llama-server with `--cache-reuse`, oMLX with its block
    # cache) get a clean hit on the entire system prompt. Mutating the
    # system prompt with timestamps invalidates the prefix.
    now = datetime.now().astimezone()
    date_context = (
        f"[Context — current date/time for relative expressions: {now.isoformat()}]\n\n"
    )
    system_prompt = req.system or INTENT_SYSTEM_PROMPT
    user_message = date_context + req.text

    def _do() -> str:
        with m._llm_lock:
            return m.llm.generate(
                prompt=user_message,
                system_prompt=system_prompt,
                max_tokens=400,
                temperature=0.0,
            )

    raw = await _run_in_thread(_do)

    # Reuse the same lenient JSON extraction from cli_intent
    from localai.cli_intent import _parse_json
    try:
        data = _parse_json(raw)
    except ValueError:
        data = {"intent": "unknown", "english": req.text, "params": {}, "_raw_llm": raw}
    data.setdefault("intent", "unknown")
    data.setdefault("english", req.text)
    data.setdefault("params", {})
    # Log the classification so /tmp/localai-server.err.log has a forensic
    # record of every intent decision (input → output). Critical for debugging
    # downstream dispatcher failures.
    _emit(
        f"[intent] in={req.text!r} "
        f"out={json.dumps(data, ensure_ascii=False)}"
    )
    return data


# ─── /intent_fast — small-model + structured-output shortcut ────────────
# Prompts and schemas live in localai.intent_prompts so the eval harness
# (scripts/bench_intent_fast.py) can A/B variants without touching this file.


async def _oml_constrained(
    *,
    endpoint_url: str,
    api_key: str,
    model: str,
    system: str,
    user: str,
    constraint: dict[str, Any],
    max_tokens: int,
) -> str:
    """POST a chat-completion request with `structured_outputs` (oMLX/vLLM
    extension). Returns the raw assistant content string. Caller parses."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "structured_outputs": constraint,
        "chat_template_kwargs": NO_THINKING,
    }
    async with httpx.AsyncClient(timeout=30.0, headers=headers) as c:
        r = await c.post(f"{endpoint_url.rstrip('/')}/v1/chat/completions", json=body)
        r.raise_for_status()
        data = r.json()
    return data["choices"][0]["message"]["content"]


@app.post("/intent_fast")
async def intent_fast(req: IntentRequest) -> dict[str, Any]:
    """Two-stage intent via a small model with structured outputs.

    Stage A: oMLX `choice` constraint over the full intent vocabulary —
    one or two tokens, sub-100ms warm.
    Stage B: oMLX `json` schema constraint for the matched intent's params,
    only for "simple" intents (open_app, weather, system, search, speak,
    unknown). Complex intents (calendar, reminder, note, message, email,
    timer, alarm) fall through to /intent on the 32B model where date math
    and multi-language content extraction are more reliable.

    Any error in the fast path also falls through to /intent — the small
    model + structured outputs is an optimization, not a hard dependency.
    """
    m = _models_or_500()
    fast_model = m.config.models.llm_intent_fast_model.strip()
    if not fast_model:
        # Fast path disabled — caller can still hit /intent_fast and get the
        # same result, just via the slower 32B path.
        return await intent(req)

    try:
        ep = resolve_llm_backend(m.config.models)
    except Exception:
        logger.exception("resolve_llm_backend failed; falling back to /intent")
        return await intent(req)

    try:
        with measure("intent_fast.classify", model=fast_model) as mt:
            label_raw = await _oml_constrained(
                endpoint_url=ep.url,
                api_key=ep.api_key,
                model=fast_model,
                system=CLASSIFIER_SYSTEM,
                user=req.text,
                constraint={"choice": ALL_INTENT_LABELS},
                max_tokens=8,
            )
            label = _strip_chat_end_tokens(label_raw)
            mt["label"] = label
    except Exception as exc:
        logger.warning("intent_fast classify failed (%s); falling back to /intent", exc)
        return await intent(req)

    if label not in SIMPLE_INTENTS:
        _emit(f"[intent_fast] in={req.text!r} label={label} → escalate")
        return await intent(req)

    if label == "unknown":
        # Skip the param-extraction round-trip — `unknown` has no params.
        result = {"intent": "unknown", "english": req.text, "params": {}}
        _emit(f"[intent_fast] in={req.text!r} out={json.dumps(result, ensure_ascii=False)}")
        return result

    schema = stage_b_schema(label)
    try:
        with measure("intent_fast.params", model=fast_model, intent=label) as mt:
            raw = await _oml_constrained(
                endpoint_url=ep.url,
                api_key=ep.api_key,
                model=fast_model,
                system=PARAMS_SYSTEM_TEMPLATE.format(intent=label),
                user=req.text,
                constraint={"json": schema},
                max_tokens=500,
            )
            # raw_decode tolerates trailing chat-end tokens (gemma) after JSON.
            payload, _ = json.JSONDecoder().raw_decode(raw.lstrip())
            mt["chars"] = len(raw)
    except Exception as exc:
        logger.warning(
            "intent_fast params (%s) failed (%s); falling back to /intent",
            label, exc,
        )
        return await intent(req)

    result = {
        "intent": label,
        "english": payload.get("english", req.text),
        "params": payload.get("params", {}),
    }
    _emit(
        f"[intent_fast] in={req.text!r} "
        f"out={json.dumps(result, ensure_ascii=False)}"
    )
    return result


# ─── /annotate — web UI for labelling captured utterances ────────────────


_ANNOTATE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>LocalAI annotator</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.5 -apple-system, system-ui, sans-serif;
         max-width: 900px; margin: 24px auto; padding: 0 16px; }
  h1 { font-size: 18px; margin: 0 0 8px; }
  .toolbar { display: flex; gap: 8px; align-items: center; margin-bottom: 16px;
             padding-bottom: 12px; border-bottom: 1px solid #8884; }
  button { font: inherit; padding: 6px 12px; cursor: pointer;
           border: 1px solid #8888; border-radius: 6px; background: #fff2; }
  button.primary { background: #4a90e2; color: white; border-color: #4a90e2; }
  button.success { background: #5fb364; color: white; border-color: #5fb364; }
  button.danger  { background: #e85a5a; color: white; border-color: #e85a5a;
                   margin-left: auto; }
  button:disabled { opacity: 0.4; cursor: not-allowed; }
  .row { border: 1px solid #8884; border-radius: 8px; padding: 12px;
         margin-bottom: 10px; }
  .row.annotated { border-left: 3px solid #5fb364; }
  .row.fixed     { border-left: 3px solid #f0a040; }
  .meta { font-size: 12px; color: #888; margin-bottom: 6px; display: flex;
          gap: 12px; flex-wrap: wrap; }
  .transcript { font-size: 16px; margin: 4px 0; }
  .pipeline { font-size: 13px; color: #666; margin: 4px 0; font-family:
              ui-monospace, Menlo, monospace; }
  .actions { display: flex; gap: 6px; margin-top: 6px; align-items: center; }
  .fix-form { margin-top: 10px; padding: 10px; background: #8881; border-radius: 6px;
              display: none; }
  .fix-form.open { display: block; }
  .fix-form label { display: block; font-size: 12px; color: #888;
                    margin: 6px 0 2px; }
  .fix-form input, .fix-form select, .fix-form textarea {
    width: 100%; box-sizing: border-box; font: inherit;
    padding: 4px 6px; border: 1px solid #8888; border-radius: 4px;
    background: #fff2;
  }
  .fix-form textarea { font-family: ui-monospace, Menlo, monospace;
                       font-size: 12px; }
  audio { width: 100%; margin: 6px 0; }
  .badge { display: inline-block; padding: 1px 6px; border-radius: 3px;
           font-size: 11px; background: #8883; }
  .badge.ok  { background: #5fb36444; }
  .badge.bad { background: #e85a5a44; }
  .dispatch-result { margin-top: 8px; padding: 6px 10px; border-radius: 4px;
                     font-size: 13px; font-family: ui-monospace, Menlo, monospace; }
  .dispatch-result.ok  { background: #5fb36422; border-left: 3px solid #5fb364; }
  .dispatch-result.bad { background: #e85a5a22; border-left: 3px solid #e85a5a; }
  .stats { display: flex; gap: 16px; flex-wrap: wrap; margin: 12px 0;
           padding: 10px; background: #8881; border-radius: 6px;
           font-size: 12px; }
  .stats table { border-collapse: collapse; }
  .stats th, .stats td { padding: 2px 8px; text-align: left;
                          border-bottom: 1px solid #8883; }
  .stats th { font-weight: 600; }
  .stats td.num { text-align: right; font-variant-numeric: tabular-nums; }
  .stats .miss-sample { font-family: ui-monospace, Menlo, monospace;
                         font-size: 11px; color: #888; max-width: 600px; }
  .stats details summary { cursor: pointer; }
</style>
</head>
<body>
  <h1>LocalAI annotator</h1>
  <div class="toolbar">
    <span id="stat">loading…</span>
    <span style="flex:1"></span>
    <button onclick="load()">Refresh</button>
    <button onclick="exportAll()">Export training pairs</button>
  </div>
  <div id="stats" class="stats" style="display:none"></div>
  <div id="list"></div>

<script>
// Legacy intent vocabulary — used when a row was classified by gemma /
// Qwen (no skill trigger). Skill rows use the dynamic SKILLS list, fetched
// from /skills.
const INTENTS = ["note","reminder","calendar","message","email","timer",
  "alarm","search","open_app","weather","system","speak","unknown"];
let SKILLS = [];  // populated by load() from /skills

async function load() {
  // Fetch events, skills, and stats in parallel — annotator UI is read-
  // heavy, this keeps the page responsive even with hundreds of events.
  const [evRes, skRes, stRes] = await Promise.all([
    fetch("/annotate/events?limit=100"),
    fetch("/skills"),
    fetch("/annotate/stats?days=7"),
  ]);
  const data = await evRes.json();
  const sk = await skRes.json();
  const st = await stRes.json();
  SKILLS = (sk.skills || []).map(s => s.name);
  renderStats(st);
  document.getElementById("stat").textContent =
    `${data.length} utterance(s) · ` +
    `${data.filter(u => u.annotation).length} annotated · ` +
    `${SKILLS.length} skill(s) loaded`;
  const list = document.getElementById("list");
  list.innerHTML = "";
  for (const u of data) list.appendChild(renderRow(u));
}

function renderStats(st) {
  const panel = document.getElementById("stats");
  if (!st || !st.skills) { panel.style.display = "none"; return; }
  const rows = (st.skills || []).map(s => `
    <tr>
      <td>${escapeHtml(s.skill)}${s.loaded ? "" : " <em>(unloaded)</em>"}</td>
      <td class="num">${s.activation}</td>
      <td class="num">${s.confusion_in}</td>
      <td class="num">${s.confusion_out}</td>
    </tr>`).join("");
  const missSample = (st.trigger_misses?.sample || [])
    .slice(0, 5)
    .map(m => `<div class="miss-sample">#${m.uid} → ${escapeHtml(m.prefix_text || "")}</div>`)
    .join("");
  const conf = (st.confusion_pairs || []).slice(0, 5).map(c =>
    `<div class="miss-sample">#${c.uid}: ${escapeHtml(c.from)} → ${escapeHtml(c.to)}</div>`
  ).join("");
  panel.innerHTML = `
    <div>
      <strong>Skill activity (last ${st.since_days}d)</strong>
      <table>
        <tr><th>skill</th><th>fired</th><th>→fixed</th><th>fixed→</th></tr>
        ${rows || '<tr><td colspan="4"><em>no activity</em></td></tr>'}
      </table>
    </div>
    <div>
      <strong>Trigger misses: ${st.trigger_misses?.count || 0}</strong>
      <details><summary>recent prefixes</summary>
        ${missSample || '<em>none</em>'}
      </details>
    </div>
    <div>
      <strong>Confusion pairs</strong>
      <details><summary>recent fixes</summary>
        ${conf || '<em>none</em>'}
      </details>
    </div>
  `;
  panel.style.display = "flex";
}

function renderRow(u) {
  const row = document.createElement("div");
  row.className = "row";
  if (u.annotation) {
    row.classList.add(u.annotation.correct ? "annotated" : "fixed");
  }
  const stt = u.stt || {};
  const intent = u.intent || {};
  const dispatch = u.dispatch || {};
  const ann = u.annotation;
  // Prefer disk presence (set server-side) over the capture-event field —
  // some old utterances have an orphan WAV but no capture event in the
  // log because of an earlier serialization bug.
  const audioPath = (u.has_audio || (u.capture || {}).audio)
    ? `/annotate/audio/${u.uid}` : null;

  // Skill-triggered utterances skip intent classification entirely — they
  // have no `intent` event in the log, only `dispatch.intent` like
  // "skill:dictation" or "trigger:note" (older format). Fall back to
  // dispatch's intent string and pretty-print: strip the "skill:"/"trigger:"
  // prefix and tag the path as "skill" so the row still tells the story.
  const dispatchIntent = dispatch.intent || "";
  const isSkill = dispatchIntent.startsWith("skill:") || dispatchIntent.startsWith("trigger:");
  const skillName = isSkill ? dispatchIntent.split(":", 2)[1] : "";
  const displayIntent = intent.intent || (isSkill ? skillName : "?");
  const displayPath = intent.path || (isSkill ? "skill" : "?");
  const displayDuration = intent.duration_ms || dispatch.duration_ms || 0;

  // Effective intent/params for the row-level Dispatch button: annotation
  // overrides win over the original pipeline output. For skill rows, the
  // dispatch button uses the skill's display name so re-runs go through
  // the same legacy HANDLERS pathway (good enough for now — re-firing a
  // skill from the annotator isn't in scope yet).
  const effIntent = (ann && ann.intent) || intent.intent || (isSkill ? skillName : "unknown");
  const effParams = (ann && ann.params) || intent.params || {};
  row.dataset.intent = effIntent;
  row.dataset.params = JSON.stringify(effParams);

  const meta = [
    `#${u.uid}`,
    (u.capture||{}).ts || "",
    `path: ${displayPath}`,
    `${displayDuration}ms`,
  ].filter(Boolean).join(" · ");

  const dispatchBadge = dispatch.ok === true ? '<span class="badge ok">ok</span>'
    : dispatch.ok === false ? '<span class="badge bad">fail</span>' : "";

  // Pipeline line: for skill rows, render "skill:NAME → result". For
  // legacy intent rows, the original "intent(params) → result" form.
  const pipelineBody = isSkill
    ? `<strong>skill:${escapeHtml(skillName)}</strong>`
    : `${escapeHtml(intent.intent || "?")}(${escapeHtml(JSON.stringify(intent.params || {}))})`;

  row.innerHTML = `
    <div class="meta">${meta}</div>
    <div class="transcript">${escapeHtml(stt.text || "(no transcript)")}</div>
    <div class="pipeline">
      ${pipelineBody}
      ${dispatchBadge}
      ${dispatch.result ? "→ " + escapeHtml(dispatch.result) : ""}
    </div>
    ${audioPath ? `<audio controls preload="none" src="${audioPath}"></audio>` : ""}
    <div class="actions">
      <button class="success" onclick="markCorrect(${u.uid}, this)">✓ Correct</button>
      <button onclick="toggleFix(this)">✗ Fix…</button>
      <button onclick="dispatchRow(this)">▶ Dispatch</button>
      ${ann ? `<span class="badge">annotated · ${ann.correct ? "ok" : "fixed"}</span>` : ""}
      <button class="danger" onclick="deleteUtterance(${u.uid}, this)">Delete</button>
    </div>
    <div class="fix-form">
      <label>Transcript</label>
      <input type="text" data-field="transcript"
             value="${escapeAttr(ann?.transcript ?? stt.text ?? "")}">
      <label>Intent (legacy classifier)</label>
      <select data-field="intent">
        ${INTENTS.map(i => {
          const sel = (ann?.intent ?? intent.intent) === i ? " selected" : "";
          return `<option value="${i}"${sel}>${i}</option>`;
        }).join("")}
      </select>
      <label>Expected skill ${isSkill ? `(was: <strong>${escapeHtml(skillName)}</strong>)` : ""}</label>
      <select data-field="expected_skill">
        <option value="">(no skill — legacy intent path)</option>
        ${SKILLS.map(s => {
          const sel = (ann?.expected_skill ?? skillName) === s ? " selected" : "";
          return `<option value="${s}"${sel}>${s}</option>`;
        }).join("")}
      </select>
      <label>Params (JSON)</label>
      <textarea data-field="params" rows="3">${
        escapeHtml(JSON.stringify(ann?.params ?? intent.params ?? {}, null, 2))
      }</textarea>
      <label>Note (optional)</label>
      <input type="text" data-field="note" value="${escapeAttr(ann?.note ?? "")}">
      <div class="actions">
        <button class="primary"
                onclick="saveFix(${u.uid}, this)">Save</button>
        <button onclick="dispatchForm(this)">▶ Dispatch with edits</button>
        <button onclick="toggleFix(this)">Cancel</button>
      </div>
    </div>
  `;
  return row;
}

function toggleFix(btn) {
  const row = btn.closest(".row");
  row.querySelector(".fix-form").classList.toggle("open");
}

async function markCorrect(uid, btn) {
  btn.disabled = true;
  await fetch("/annotate/save", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({uid, correct: true}),
  });
  await load();
}

async function saveFix(uid, btn) {
  btn.disabled = true;
  const form = btn.closest(".fix-form");
  let params;
  try {
    params = JSON.parse(form.querySelector('[data-field="params"]').value || "{}");
  } catch (e) {
    alert("Params is not valid JSON: " + e.message);
    btn.disabled = false;
    return;
  }
  const expectedSkill = form.querySelector('[data-field="expected_skill"]').value;
  const body = {
    uid, correct: false,
    transcript: form.querySelector('[data-field="transcript"]').value,
    intent: form.querySelector('[data-field="intent"]').value,
    expected_skill: expectedSkill || undefined,
    params,
    note: form.querySelector('[data-field="note"]').value || undefined,
  };
  await fetch("/annotate/save", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  await load();
}

// Intents whose handlers have side effects on the user's data or other
// people. We surface a confirm() before dispatch for these so an
// accidental click in the annotator doesn't send a real message or
// create a duplicate calendar event.
const SIDE_EFFECT_INTENTS = new Set([
  "message", "email", "calendar", "reminder", "note", "timer", "alarm", "system"
]);

async function dispatchRow(btn) {
  const row = btn.closest(".row");
  const intent = row.dataset.intent;
  let params;
  try { params = JSON.parse(row.dataset.params); }
  catch (e) { alert("Bad params on row: " + e.message); return; }
  await runDispatch(row, btn, intent, params);
}

async function dispatchForm(btn) {
  const row = btn.closest(".row");
  const form = btn.closest(".fix-form");
  const intent = form.querySelector('[data-field="intent"]').value;
  let params;
  try {
    params = JSON.parse(form.querySelector('[data-field="params"]').value || "{}");
  } catch (e) {
    alert("Params is not valid JSON: " + e.message);
    return;
  }
  await runDispatch(row, btn, intent, params);
}

async function runDispatch(row, btn, intent, params) {
  if (SIDE_EFFECT_INTENTS.has(intent)) {
    if (!confirm(`Dispatch '${intent}' with these params?\\n\\n` +
                 JSON.stringify(params, null, 2) +
                 `\\n\\nThis runs the real handler — may send messages, create calendar events, etc.`)) {
      return;
    }
  }
  btn.disabled = true;
  let data;
  try {
    const r = await fetch("/annotate/dispatch", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({intent, params}),
    });
    data = await r.json();
  } catch (e) {
    data = {ok: false, result: e.message};
  }
  showDispatchResult(row, data);
  btn.disabled = false;
}

function showDispatchResult(row, data) {
  let div = row.querySelector(".dispatch-result");
  if (!div) {
    div = document.createElement("div");
    row.appendChild(div);
  }
  div.className = "dispatch-result " + (data.ok ? "ok" : "bad");
  div.textContent = (data.ok ? "✓ " : "✗ ") + (data.intent || "?") + " → " +
    (data.result || "(no result)");
}

async function deleteUtterance(uid, btn) {
  if (!confirm(`Delete utterance #${uid}?\\n\\nThis removes its events, annotations, and audio. Cannot be undone.`)) return;
  btn.disabled = true;
  const r = await fetch("/annotate/delete", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({uid}),
  });
  if (!r.ok) {
    alert("Delete failed: " + r.status);
    btn.disabled = false;
    return;
  }
  await load();
}

async function exportAll() {
  window.open("/annotate/export", "_blank");
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"
  })[c]);
}
function escapeAttr(s) { return escapeHtml(s).replace(/"/g, "&quot;"); }

load();
</script>
</body>
</html>
"""


@app.get("/annotate")
async def annotate_page() -> Response:
    return Response(content=_ANNOTATE_HTML, media_type="text/html; charset=utf-8")


@app.get("/annotate/events")
async def annotate_events(limit: int = 100) -> list[dict[str, Any]]:
    m = _models_or_500()
    return m.datalog.read_recent_utterances(limit=max(1, min(1000, limit)))


@app.get("/annotate/audio/{uid}")
async def annotate_audio(uid: int) -> Response:
    m = _models_or_500()
    path = m.datalog.audio_dir / f"cmd_{uid}.wav"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"no audio for uid={uid}")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return Response(content=data, media_type="audio/wav")


class SkillClassifyRequest(BaseModel):
    text: str


@app.post("/skills/classify")
async def skills_classify(req: SkillClassifyRequest) -> dict[str, Any]:
    """Classify the user's voice command into one of the loaded skills, or
    'none' if nothing applies.

    Replaces the per-skill regex trigger registry with a single small-LLM
    classifier. gemma sees each skill's `name` + `description` from
    frontmatter and picks one with `choice` constraint — robust to natural
    phrasing, no regex tuning, scales linearly with skill count.

    On 'none', the caller falls through to the legacy /intent_fast →
    /intent → HANDLERS path. On any error (model unavailable, registry
    empty), returns 'none' with a `reason:` so the client can decide
    whether to escalate or drop.
    """
    m = _models_or_500()
    if m.skills is None:
        return {"name": "none", "reason": "registry unavailable"}

    fast_model = m.config.models.llm_intent_fast_model.strip()
    if not fast_model:
        return {"name": "none", "reason": "fast model not configured"}

    skill_objs = [m.skills.get(n) for n in m.skills.names()]
    # Skip inactive skills (deps missing per `requires:`) — showing them
    # to gemma would let it route to a skill that immediately fails at
    # dispatch with "bin not found". The user sees the dep error once at
    # load time; the classifier doesn't repeat it.
    # A workflow with no triggers is started from the inbox, on an item. Spoken,
    # it would run with nothing to work on — and deliver that. Built-ins like
    # key-points are both, and their triggers are what says so.
    skills = [s for s in skill_objs if s is not None and s.is_active
              and (s.triggers or not s.is_workflow)]
    if not skills:
        return {"name": "none", "reason": "no active skills loaded"}

    # System prompt — describe each skill so gemma understands what each
    # name means. Triggers are included as concrete examples but the
    # classifier isn't bound to them (semantic match, not regex).
    skill_lines = []
    for s in skills:
        triggers_hint = ", ".join(f'"{t}"' for t in s.triggers[:5]) if s.triggers else ""
        skill_lines.append(
            f"- {s.name}: {s.description}"
            + (f"\n  examples: {triggers_hint}" if triggers_hint else "")
        )
    system = (
        "You classify a voice command (Polish or English) into one of the "
        "skills below based on the user's intent. If no skill clearly "
        "applies, pick 'none' and the command will be handled by a generic "
        "intent classifier.\n\n"
        "Skills:\n"
        + "\n".join(skill_lines)
        + "\n- none: when no skill above clearly applies\n\n"
        "Reply with the skill name only."
    )
    labels = [s.name for s in skills] + ["none"]

    try:
        ep = resolve_llm_backend(m.config.models)
    except Exception as exc:
        logger.exception("resolve_llm_backend failed in skills/classify")
        return {"name": "none", "reason": f"backend unavailable: {exc}"}

    try:
        with measure("skills.classify", model=fast_model) as mt:
            label_raw = await _oml_constrained(
                endpoint_url=ep.url,
                api_key=ep.api_key,
                model=fast_model,
                system=system,
                user=req.text,
                constraint={"choice": labels},
                max_tokens=16,
            )
            label = _strip_chat_end_tokens(label_raw)
            mt["label"] = label
    except Exception as exc:
        logger.warning("skills.classify failed: %s", exc)
        return {"name": "none", "reason": str(exc)}

    if label not in labels:
        # gemma went off-rails despite choice constraint (rare; usually
        # extra whitespace handled by _strip_chat_end_tokens). Treat as
        # none rather than guess.
        _emit(f"[skills.classify] in={req.text!r} label={label!r} (off-rails) → none")
        return {"name": "none", "reason": f"unexpected label: {label!r}"}

    _emit(f"[skills.classify] in={req.text!r} → {label}")
    return {"name": label}


class AppSelectRequest(BaseModel):
    spoken: str


@app.post("/apps/select")
async def apps_select(req: AppSelectRequest) -> dict[str, Any]:
    """Resolve a spoken app name to an installed app: the embedding head
    when it is confident, gemma `choice` otherwise (see app_select.py).

    `app` null with `via` "embed"/"llm" is an explicit NONE — no installed
    app matches. `via` "error" means gemma could not be asked, which the
    caller must not read as NONE. `p` and `guess` are the head's view even
    when it deferred, so a log line shows how close it came."""
    m = _models_or_500()
    apps = installed_apps()
    # A worker thread, not the inference executor: neither selector touches
    # MLX, and gemma's ~800ms round trip must not queue transcriptions.
    with measure("apps.select") as mt:
        sel = await asyncio.to_thread(m.app_selector.select, req.spoken, list(apps))
        mt["via"] = sel.via
        mt["app"] = sel.app
    p = "-" if sel.p is None else f"{sel.p:.2f}"
    _emit(f"[apps.select] in={req.spoken!r} → {sel.app!r} via={sel.via} head={sel.guess!r}@{p}")
    return {
        "app": sel.app,
        "path": apps.get(sel.app) if sel.app else None,
        "via": sel.via,
        "p": sel.p,
        "guess": sel.guess,
        "error": sel.error,
    }


@app.get("/skills")
def list_skills() -> dict[str, Any]:
    """Enumerate the skill registry — used by the annotator dropdown to
    let users mark which skill *should* have triggered when they're
    fixing a row. Reflects whatever's currently loaded (built-ins + user
    overrides), updates with the watcher's hot reload. Inactive skills
    (deps missing per `requires:`) are returned but flagged so the UI
    can show why they won't fire."""
    m = _models_or_500()
    if m.skills is None:
        return {"skills": []}
    out = []
    for name in sorted(m.skills.names()):
        skill = m.skills.get(name)
        if skill is None:
            continue
        out.append({
            "name": skill.name,
            "description": skill.description,
            "triggers": list(skill.triggers),
            "dispatch_kind": skill.kind,
            "permissions": list(skill.permissions),
            "license": skill.license,
            "compatibility": skill.compatibility,
            "active": skill.is_active,
            "inactive_reason": skill.inactive_reason,
        })
    return {"skills": out}


@app.get("/annotate/stats")
def annotate_stats(days: int = 7) -> dict[str, Any]:
    """Per-skill activation, trigger-miss, and confusion stats over the
    last `days` days.

    Three numbers per skill matter for "is the regex registry good
    enough":
      - `activation`: how many times this skill actually fired (dispatch
        event with intent="skill:<name>" or legacy "trigger:<name>").
      - `confusion_in`: how many annotations renamed *another* row
        TO this skill ("user said it should have been me").
      - `confusion_out`: how many annotations renamed THIS skill
        elsewhere ("user said this row was wrongly classified as me").

    Plus registry-wide:
      - `trigger_misses`: count of `trigger_miss` events. Sample of
        recent prefixes included so you can eyeball what the regex
        misses.
    """
    from datetime import timedelta
    m = _models_or_500()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).isoformat()

    activation: dict[str, int] = {}
    misses: list[dict[str, Any]] = []
    miss_count = 0

    # Pull events newest-first, stop scanning when we hit the cutoff.
    events = m.datalog._read_jsonl(m.datalog._events_path)  # type: ignore[attr-defined]
    for ev in events:
        ts = ev.get("ts", "")
        if ts < cutoff:
            continue
        t = ev.get("type")
        if t == "dispatch":
            intent = ev.get("intent", "")
            if intent.startswith("skill:") or intent.startswith("trigger:"):
                name = intent.split(":", 1)[1]
                activation[name] = activation.get(name, 0) + 1
        elif t == "trigger_miss":
            miss_count += 1
            if len(misses) < 30:  # sample, not the full list
                misses.append({
                    "uid": ev.get("uid"),
                    "ts": ts,
                    "prefix_text": ev.get("prefix_text", ""),
                    "skill_count": ev.get("skill_count", 0),
                })

    # Confusion: walk annotations, look up the corresponding dispatch
    # event to see what the row's *original* skill was. (joins by uid)
    confusion_in: dict[str, int] = {}
    confusion_out: dict[str, int] = {}
    confusion_pairs: list[dict[str, Any]] = []
    annotations = m.datalog._read_jsonl(m.datalog._annotations_path)  # type: ignore[attr-defined]
    dispatch_by_uid: dict[int, str] = {}
    for ev in events:
        if ev.get("type") == "dispatch":
            uid = ev.get("uid")
            if uid is not None:
                dispatch_by_uid[uid] = ev.get("intent", "")
    for ann in annotations:
        ts = ann.get("ts", "")
        if ts < cutoff:
            continue
        expected = ann.get("expected_skill")
        if not expected:
            continue
        uid = ann.get("uid")
        original_intent = dispatch_by_uid.get(uid, "")
        original_skill = (
            original_intent.split(":", 1)[1]
            if original_intent.startswith(("skill:", "trigger:"))
            else None
        )
        confusion_in[expected] = confusion_in.get(expected, 0) + 1
        if original_skill and original_skill != expected:
            confusion_out[original_skill] = confusion_out.get(original_skill, 0) + 1
            confusion_pairs.append({
                "uid": uid, "from": original_skill, "to": expected,
                "ts": ts,
            })

    # Build per-skill rows, including currently-loaded skills with zero
    # activation (so dead skills are visible).
    loaded = []
    if m.skills is not None:
        loaded = sorted(m.skills.names())
    rows = []
    for name in sorted(set(loaded) | set(activation.keys())
                       | set(confusion_in.keys()) | set(confusion_out.keys())):
        rows.append({
            "skill": name,
            "loaded": name in loaded,
            "activation": activation.get(name, 0),
            "confusion_in": confusion_in.get(name, 0),
            "confusion_out": confusion_out.get(name, 0),
        })

    return {
        "since_days": days,
        "skills": rows,
        "trigger_misses": {
            "count": miss_count,
            "sample": misses,  # most recent N, newest first
        },
        "confusion_pairs": confusion_pairs[:30],
    }


class AnnotationRequest(BaseModel):
    uid: int
    correct: bool
    transcript: str | None = None
    intent: str | None = None
    expected_skill: str | None = None
    params: dict[str, Any] | None = None
    note: str | None = None


@app.post("/annotate/save")
async def annotate_save(req: AnnotationRequest) -> dict[str, Any]:
    m = _models_or_500()
    m.datalog.annotate(
        uid=req.uid, correct=req.correct,
        transcript=req.transcript, intent=req.intent,
        expected_skill=req.expected_skill,
        params=req.params, note=req.note,
    )
    return {"ok": True, "uid": req.uid}


class DeleteRequest(BaseModel):
    uid: int


@app.post("/annotate/delete")
async def annotate_delete(req: DeleteRequest) -> dict[str, Any]:
    """Hard-delete every event, annotation, and audio file for the uid.
    Irreversible — the UI shows a confirm prompt before calling this."""
    m = _models_or_500()
    report = m.datalog.delete_uid(req.uid)
    _emit(f"[annotate] delete uid={req.uid} removed={report}")
    return {"ok": True, "uid": req.uid, "removed": report}


class DispatchRequest(BaseModel):
    intent: str
    params: dict[str, Any] = Field(default_factory=dict)


@app.post("/annotate/dispatch")
async def annotate_dispatch(req: DispatchRequest) -> dict[str, Any]:
    """Run the dispatcher synchronously with the given intent + params.

    Used by the annotator UI as a "test what would happen" button. Note
    this calls the SAME handlers a real wake-word command would: opening
    apps is harmless, but message/email/calendar/reminder/note will
    actually create things in the user's data. The UI surfaces a
    confirm() before invoking on side-effecting intents.
    """
    from localai.cli_dispatch import HANDLERS, handle_unknown

    handler = HANDLERS.get(req.intent)
    try:
        if handler is None:
            handle_unknown(req.intent, "")
            return {"ok": False, "intent": req.intent,
                    "result": f"unknown intent: {req.intent}"}
        result = handler(req.params)
        _emit(f"[annotate] dispatch intent={req.intent} ok=True result={result!r}")
        return {"ok": True, "intent": req.intent, "result": str(result)}
    except Exception as exc:
        _emit(f"[annotate] dispatch intent={req.intent} ok=False error={exc!r}")
        return {"ok": False, "intent": req.intent, "result": str(exc)}


@app.get("/annotate/export")
async def annotate_export() -> Response:
    """Stream all annotated utterances as JSONL — ready for fine-tuning
    or as the corpus for embedding+kNN."""
    m = _models_or_500()
    lines = []
    for pair in m.datalog.iter_export_pairs():
        lines.append(json.dumps(pair, ensure_ascii=False))
    body = "\n".join(lines) + ("\n" if lines else "")
    return Response(
        content=body, media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="training_pairs.jsonl"'},
    )


# ─── /skills/run — direct skill execution (no voice) ─────────────────────
#
# Server-side twin of pipeline._handle_llm_skill for button-driven
# clients (Stream Deck "Run skill" key, curl). Only `kind: llm` skills —
# note/dictation dispatch is menu-app-native (osascript in the user
# session) and has no server equivalent.


def _srv_notify(title: str, message: str) -> None:
    import subprocess

    def q(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    subprocess.run(
        ["osascript", "-e",
         f'display notification "{q(message[:200])}" with title "{q(title)}"'],
        capture_output=True, timeout=5.0, check=False,
    )


def _srv_frontmost() -> str:
    # App name + front window title ("App — Title"); degrades to bare
    # app name without the Accessibility grant. Shared with the voice path.
    from localai.selection import read_frontmost
    return read_frontmost()


class SkillRunRequest(BaseModel):
    name: str
    # Fills the {transcript} placeholder — the button's "parameters",
    # equivalent to the words after the trigger phrase in the voice path.
    transcript: str = ""


@app.post("/skills/run")
async def skills_run(req: SkillRunRequest) -> dict[str, Any]:
    m = _models_or_500()
    if m.skills is None:
        raise HTTPException(503, "skill registry unavailable")
    skill = m.skills.get(req.name)
    if skill is None:
        raise HTTPException(404, f"unknown skill: {req.name}")
    if skill.inactive_reason:
        raise HTTPException(409, f"skill inactive: {skill.inactive_reason}")
    if skill.kind != "llm":
        raise HTTPException(400, f"only kind=llm skills can run here (got {skill.kind})")

    dispatch = skill.dispatch
    inputs = list(dispatch.get("inputs", []) or [])
    output_spec = str(dispatch.get("output", "notification") or "notification")

    from localai import outbox
    box = None
    if outbox.writes_outbox(dispatch):
        try:
            box = outbox.resolve(m.config.outboxes, dispatch)
        except outbox.OutboxError as exc:
            raise HTTPException(409, str(exc)) from exc

    context: dict[str, str] = {"transcript": req.transcript}
    if "clipboard" in inputs or "selection" in inputs:
        context["clipboard"] = await _run_in_thread(_reg_pbpaste)
    if "selection" in inputs:
        # Button press = the snapshot moment, so a live read here has the
        # same semantics as the menu app's snapshot-at-wake. Empty →
        # clipboard fallback (no Accessibility grant, nothing selected).
        from localai.selection import read_selection
        sel = await _run_in_thread(read_selection)
        context["selection"] = sel or context.get("clipboard", "")
    if "frontmost" in inputs:
        context["frontmost"] = await _run_in_thread(_srv_frontmost)

    prompt = skill.body
    for key, value in context.items():
        prompt = prompt.replace("{" + key + "}", value)

    # Same backend-label mapping as pipeline._resolve_skill_backend, then
    # straight through the /llm endpoint logic (model override, haiku).
    model_override: str | None = None
    backend_route: str | None = None
    if skill.backend == "gemma":
        model_override = m.config.models.llm_intent_fast_model or None
    elif skill.backend == "haiku":
        model_override = m.config.models.llm_haiku_model or None
        backend_route = "haiku"
    elif skill.backend and skill.backend != "default":
        model_override = skill.backend
    response = (await llm(LLMRequest(
        prompt=prompt, max_tokens=1000, temperature=0.0,
        model=model_override, backend=backend_route,
    )))["text"].strip()

    # Route to sinks — same semantics as the voice path, including the
    # empty-result guard (stale clipboard → tell, don't queue noise).
    source_snippet = context.get("selection") or context.get("clipboard", "")
    empty = not response or response.strip() in ("[]", "{}")
    note = ""
    if "inbox" in output_spec and empty:
        snip = source_snippet.strip()
        note = (f"pusty wynik — w schowku było: „{snip[:60]}”" if snip
                else "pusty wynik — schowek był pusty")
    elif "inbox" in output_spec:
        m.inbox.add(skill=skill.name, snippet=source_snippet,
                    transcript=req.transcript, response=response)
        note = "w inboxie ✓"
    if "clipboard" in output_spec and not empty:
        await _run_in_thread(_reg_pbcopy, response)
    if "notification" in output_spec:
        await _run_in_thread(_srv_notify, f"LocalAI: {skill.name}", response[:200])
    elif "inbox" in output_spec:
        await _run_in_thread(_srv_notify, f"LocalAI: {skill.name}", note)
    elif output_spec == "clipboard":
        await _run_in_thread(_srv_notify, f"LocalAI: {skill.name}", response[:80])

    if box is not None:
        try:
            sent = await asyncio.to_thread(
                outbox.deliver, box,
                outbox.filename_for(dispatch, response, fallback=skill.name), response)
            out_note = f"{box.label}: {sent.name}"
        except outbox.OutboxError as exc:
            logger.exception("[skills.run] outbox delivery failed for %s", skill.name)
            out_note = str(exc)
            if not empty:
                await _run_in_thread(_reg_pbcopy, response)
                out_note += " — wynik w schowku"
        note = f"{note}; {out_note}" if note else out_note
        await _run_in_thread(_srv_notify, f"LocalAI: {skill.name} → outbox", out_note)

    logger.info("[skills.run] %s output=%s chars=%d empty=%s",
                skill.name, output_spec, len(response), empty)
    return {"ok": not empty, "skill": skill.name, "output": output_spec,
            "chars": len(response), "empty": empty, "note": note}


# ─── /inbox — background-skill result queue ──────────────────────────────
#
# Skills with `output: inbox` land here instead of the clipboard: the
# user copies a snippet while reading, speaks a command, keeps reading —
# and reviews the results later at /inbox (flashcards, explanations,
# fact-checks, whatever future skills produce). The UI is skill-agnostic;
# see inbox_ui.py.


class InboxAddRequest(BaseModel):
    skill: str
    snippet: str = ""
    transcript: str = ""
    response: str
    uid: int | None = None


class InboxUpdateRequest(BaseModel):
    id: str
    # `lane` is where the item sits in the machine, `read` is whether the
    # user has looked at it. `status` is the pre-lane field that conflated
    # the two; still accepted so an old client cannot 422, never written
    # by this server's own UI.
    lane: str | None = None
    read: bool | None = None
    status: str | None = None
    starred: bool | None = None
    note: str | None = None
    response: str | None = None
    exported: str | None = None  # "" clears the stamp (edited after export)


class InboxDeleteRequest(BaseModel):
    id: str


class InboxMarkExportedRequest(BaseModel):
    ids: list[str]


class WorkflowRunRequest(BaseModel):
    item_id: str
    workflow: str


@app.get("/status")
async def status() -> dict[str, Any]:
    """What is running, what is queued, what failed, what needs me.

    Folds the inbox journal and reads the voice-memo pipeline's own
    records (see localai.status). Runs off the event loop because it
    shells out to launchctl — cheap, but not zero.
    """
    from localai.status import snapshot
    m = _models_or_500()
    return await _run_in_thread(snapshot, m.inbox)


@app.get("/inbox")
async def inbox_page() -> Response:
    from localai.inbox_ui import INBOX_HTML
    return Response(content=INBOX_HTML, media_type="text/html; charset=utf-8")


@app.get("/inbox/items")
async def inbox_items() -> list[dict[str, Any]]:
    m = _models_or_500()
    return m.inbox.items()


@app.post("/inbox/add")
async def inbox_add(req: InboxAddRequest) -> dict[str, Any]:
    m = _models_or_500()
    item = m.inbox.add(
        skill=req.skill, snippet=req.snippet, transcript=req.transcript,
        response=req.response, uid=req.uid,
    )
    logger.info("[inbox] add skill=%s id=%s chars=%d",
                req.skill, item["id"], len(req.response))
    return {"ok": True, "id": item["id"]}


class InboxIngestRequest(BaseModel):
    text: str
    # What produced it — shown as the badge, and the thing a skill filter
    # filters on. "voice-memo" for the transcript stage.
    skill: str = "voice-memo"
    source: str = "memo"
    meta: dict[str, Any] = Field(default_factory=dict)


@app.post("/inbox/ingest")
async def inbox_ingest(req: InboxIngestRequest) -> dict[str, Any]:
    """Take content from outside the voice path into the library.

    The server hashes the text rather than trusting a caller-supplied
    digest: the identity rule is one-way (later stages key their output
    on it) and it belongs in exactly one place. sha256 of the text as
    written, not of the source bytes and not normalised — the text is
    what the downstream LLM stages actually consume, so a re-transcription
    producing identical text correctly lands on the same key, and a
    normalisation rule would be one more thing that could change and move
    every hash with it.

    Idempotent by content: re-posting the same text returns the existing
    item instead of a second copy, so a caller that lost its ledger
    replays harmlessly.
    """
    import hashlib

    m = _models_or_500()
    text = req.text.strip()
    if not text:
        raise HTTPException(422, "empty text")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()

    existing = m.inbox.find_by_content_hash(digest)
    if existing is not None:
        return {"ok": True, "id": existing["id"], "duplicate": True,
                "content_hash": digest}

    item = m.inbox.add(
        skill=req.skill, snippet="", transcript="", response=text,
        source=req.source, content_hash=digest, meta=req.meta or None,
    )
    logger.info("[inbox] ingest source=%s skill=%s id=%s chars=%d hash=%s",
                req.source, req.skill, item["id"], len(text), digest[:12])
    return {"ok": True, "id": item["id"], "duplicate": False,
            "content_hash": digest}


@app.post("/inbox/update")
async def inbox_update(req: InboxUpdateRequest) -> dict[str, Any]:
    m = _models_or_500()
    changes = {k: v for k, v in
               (("lane", req.lane), ("read", req.read), ("status", req.status),
                ("starred", req.starred), ("note", req.note),
                ("response", req.response), ("exported", req.exported))
               if v is not None}
    if not m.inbox.update(req.id, **changes):
        raise HTTPException(status_code=404, detail=f"unknown id or no valid change: {req.id}")
    return {"ok": True}


@app.post("/inbox/mark-exported")
async def inbox_mark_exported(req: InboxMarkExportedRequest) -> dict[str, Any]:
    """Stamp a batch of items as included in an Anki export, so the next
    export skips them by default (UI sends the ids it just downloaded)."""
    m = _models_or_500()
    marked = m.inbox.mark_exported(req.ids)
    logger.info("[inbox] mark-exported %d/%d", marked, len(req.ids))
    return {"ok": True, "marked": marked}


@app.post("/inbox/delete")
async def inbox_delete(req: InboxDeleteRequest) -> dict[str, Any]:
    m = _models_or_500()
    if not m.inbox.delete(req.id):
        raise HTTPException(status_code=404, detail=f"unknown id: {req.id}")
    return {"ok": True}


# ─── /workflows — take an offer without typing ───────────────────────────
#
# The offers were already on the item; taking one meant retyping its name
# into a terminal. This is the click, and it is the only thing in the
# system that starts generation — the timer annotates, a person generates
# (CLAUDE.md > Workflows).
#
# It runs on the *group* the item belongs to, because that is the unit the
# workflow declares: clicking one memo from a tango class produces the
# note for the class.


def _resolve_workflow(
    m: Any, item_id: str, name: str,
) -> tuple[Any, Any, dict[str, Any], bool]:
    """The item, its skill, its vault, and whether this is an override —
    or an HTTPException saying why not."""
    item = next((i for i in m.inbox.items() if i["id"] == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown item: {item_id}")
    proposal = (item.get("proposals") or {}).get(name) or {}
    override = not proposal.get("proposed")
    if override and name not in (m.config.workflows.manual or []):
        # The proposal is the authorisation for anything the machine
        # offers. Without this the offers would be decoration and any
        # workflow could run on anything, which is the shape the design
        # moved away from when the vault stopped deciding what may be
        # considered. `workflows.manual` in config is the deliberate
        # exception: a person overruling a classifier, named in advance.
        raise HTTPException(status_code=400,
                            detail=f"{name} was not proposed for this item, and "
                                   "is not in workflows.manual")
    if m.skills is None:
        raise HTTPException(status_code=503, detail="skill registry unavailable")
    # A proposal records which vault the workflow belonged to. Without one
    # — the override path — the registry has to be searched for it.
    vault_name = proposal.get("vault") or _vault_of(m, name)
    skill = m.skills.get(name, vault=vault_name) if vault_name else m.skills.get(name)
    if skill is None or not skill.is_workflow:
        raise HTTPException(status_code=404, detail=f"unknown workflow: {name}")
    vault = next((v for v in m.config.vaults if v.name == vault_name), None)
    if vault_name and vault is None:
        raise HTTPException(status_code=404, detail=f"unknown vault: {vault_name}")
    return skill, vault, item, override


def _vault_of(m: Any, name: str) -> str | None:
    """Which vault owns this workflow, if any."""
    for vault in m.config.vaults:
        if any(s.name == name and s.vault == vault.name
               for s in m.skills.workflows(vault.name)):
            return vault.name
    return None


@app.post("/workflows/run")
async def workflows_run(req: WorkflowRunRequest) -> dict[str, Any]:
    """Queue a run and return at once. The work happens on a worker."""
    from localai.workflows import run_workflow

    m = _models_or_500()
    skill, vault, item, override = _resolve_workflow(m, req.item_id, req.workflow)

    existing = m.runs.active_for(req.workflow, req.item_id)
    if existing is not None:
        # Not an error. A second click while the first is still going
        # wants to know about that run, not to start a rival one.
        return {"ok": True, "run": existing.as_dict(), "already_running": True}

    # A click on an item that already has a note can only mean re-run;
    # without this the selection filter would drop it and the click would
    # silently do nothing.
    redo = (item.get("stages") or {}).get(req.workflow, {}).get("status") == "ok"

    def go() -> int:
        return run_workflow(m.config, m.inbox, vault, skill,
                            dry_run=False, limit=1, redo=redo,
                            only_item=req.item_id, override=override)

    run = m.runs.start(workflow=req.workflow, item_id=req.item_id, fn=go)
    logger.info("[workflows] queued %s on %s (run %s, redo=%s, override=%s)",
                req.workflow, req.item_id, run.id, redo, override)
    return {"ok": True, "run": run.as_dict(), "already_running": False}


@app.get("/workflows/catalog")
async def workflows_catalog() -> dict[str, Any]:
    """Every workflow and the prompt version it is at right now.

    The inbox needs this to know which offers are still open. An item is
    not finished with a workflow because a stage record exists — it is
    finished at *that prompt*. `prompt_version` is derived from the skill
    body, so editing a prompt re-opens exactly the items it affects, and
    a surface that ignores it disagrees with the CLI about what is
    outstanding. It did: 15 items were re-runnable and the page showed
    them as done.
    """
    from localai.workflows import prompt_version

    m = _models_or_500()
    if m.skills is None:
        raise HTTPException(status_code=503, detail="skill registry unavailable")
    out: dict[str, Any] = {}
    for skill in m.skills.workflows():
        out[skill.name] = {"vault": None, "prompt_version": prompt_version(skill.body)}
    for vault in m.config.vaults:
        for skill in m.skills.workflows(vault.name):
            if skill.vault == vault.name:
                out[skill.name] = {"vault": vault.name,
                                   "prompt_version": prompt_version(skill.body)}
    manual = set(m.config.workflows.manual or [])
    for name, entry in out.items():
        entry["manual"] = name in manual
    return {"workflows": out}


@app.get("/workflows/runs")
async def workflows_runs() -> dict[str, Any]:
    """In flight, plus the last few that finished. In-memory by design —
    the durable record of a run is the item's `stages` entry."""
    m = _models_or_500()
    return {"runs": m.runs.snapshot()}


# ─── /registers — prompt-register web console (docs/registers.md) ────────
#
# Same RegisterFile the menu app mutates by voice — both processes share
# ~/.local/share/localai/registers.json and reload on external change.
# Deterministic opcodes execute in microseconds; APL renders the code
# register into a prompt and runs it through the server's default LLM
# (same path as the /llm endpoint's default branch).


def _reg_pbpaste() -> str:
    import subprocess
    cp = subprocess.run(
        ["pbpaste"], capture_output=True, text=True, timeout=2.0, check=False,
    )
    return cp.stdout or ""


def _reg_pbcopy(text: str) -> None:
    import subprocess
    subprocess.run(["pbcopy"], input=text, text=True, timeout=2.0, check=False)


class RegisterExecRequest(BaseModel):
    command: str


class RegisterPressRequest(BaseModel):
    """One composer press. `name`/`text` (when present) are applied
    before `token`, so the webapp can ship its local STO-name / SET-text
    inputs together with a GO in a single request."""

    token: str
    name: str | None = None
    text: str | None = None


# 1s clipboard cache for /registers/state only — the Stream Deck plugin
# polls at 1 Hz on top of the webapp's 2.5s, and pbpaste is a subprocess
# per call. Exec paths always read fresh.
_reg_clip_cache: tuple[float, str] = (0.0, "")


def _reg_pbpaste_for_state() -> str:
    global _reg_clip_cache
    now = time.monotonic()
    stamp, value = _reg_clip_cache
    if now - stamp < 1.0:
        return value
    value = _reg_pbpaste()
    _reg_clip_cache = (now, value)
    return value


def _registers_run_command(m: Any, text: str) -> dict[str, Any]:
    """Parse one console line (assembler mnemonics or voice grammar) and
    execute it — shared by /registers/exec (typed input) and
    /registers/press (completed compositions). Returns:

        ok:          True/False
        op:          decoded opcode ("APL @translate, r1 → …"), if parsed
        status:      one-line result on success
        error:       user-facing message on failure
        prompt:      the rendered LLM prompt (APL only — the console
                     shows it so prompt composition is inspectable)
        result:      the raw LLM response, when one was made
        duration_ms: wall time of the execute step
    """
    from localai.registers import (
        ExecContext,
        RegisterError,
        execute as execute_register_op,
        parse_console_command,
    )

    if not text:
        return {"ok": False, "error": "pusta komenda"}
    try:
        op = parse_console_command(text)
    except RegisterError as exc:
        return {"ok": False, "error": str(exc)}
    if op is None:
        return {
            "ok": False,
            "error": "nie rozumiem — wpisz help (głosowo ta fraza "
                     "poszłaby dalej do klasyfikatora gemma)",
        }

    prompt_holder: dict[str, str] = {}

    def _llm(prompt: str) -> str:
        prompt_holder["prompt"] = prompt
        with m._llm_lock:
            out = m.llm.generate(
                prompt=prompt, system_prompt="",
                max_tokens=2000, temperature=0.0,
            )
        # Full raw response for the console — the 40-char status
        # preview is not enough to judge an APL/ABS result.
        prompt_holder["result"] = out
        return out

    def _skill_body(name: str) -> str | None:
        # Only kind:llm bodies are prompts; note/dictation/shell
        # bodies are docs and would be nonsense as APL code.
        if m.skills is None:
            return None
        skill = m.skills.get(name)
        if skill is None or skill.kind != "llm":
            return None
        return skill.body

    ctx = ExecContext(
        clipboard_read=_reg_pbpaste,
        clipboard_write=_reg_pbcopy,
        # From a web console there's no meaningful "cursor" to paste
        # at — PASTE degrades to copy; the user hits ⌘V themselves.
        paste=_reg_pbcopy,
        llm=_llm,
        skill_body=_skill_body,
        last=m.register_last,
    )
    t0 = time.monotonic()
    with m.register_lock:
        try:
            status = execute_register_op(op, m.registers, ctx)
        except RegisterError as exc:
            err: dict[str, Any] = {"ok": False, "op": op.describe(), "error": str(exc)}
            # Even on refusal (e.g. the ABS echo guard) show what the
            # model actually said — that's the debugging surface.
            if "prompt" in prompt_holder:
                err["prompt"] = prompt_holder["prompt"]
            if "result" in prompt_holder:
                err["result"] = prompt_holder["result"]
            return err
        except Exception as exc:
            logger.exception("register exec failed: %r", text)
            return {"ok": False, "op": op.describe(), "error": f"błąd wykonania: {exc}"}
        m.register_last = ctx.last
    _emit(f"[registers] {op.describe()} → {status!r}")
    result: dict[str, Any] = {
        "ok": True,
        "op": op.describe(),
        "status": status,
        "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
    }
    if "prompt" in prompt_holder:
        result["prompt"] = prompt_holder["prompt"]
    if "result" in prompt_holder:
        result["result"] = prompt_holder["result"]
    return result


@app.get("/registers")
async def registers_page() -> Response:
    from localai.registers_ui import REGISTERS_HTML
    return Response(content=REGISTERS_HTML, media_type="text/html; charset=utf-8")


@app.get("/registers/state")
async def registers_state() -> dict[str, Any]:
    from localai.composer import spec_dict as composer_spec_dict
    from localai.registers import preview as reg_preview
    m = _models_or_500()
    ring = m.registers.snapshot()
    named = {n: m.registers.get_named(n) or "" for n in m.registers.named_names()}
    # kind:llm skill bodies are usable as code registers via the @name
    # fallback — list them so the library shows what's actually callable,
    # not just what the user STO'd. Saved named registers shadow skills
    # of the same name (the UI renders shadowed skills as overridden).
    skills: dict[str, str] = {}
    if m.skills is not None:
        for n in m.skills.names():
            s = m.skills.get(n)
            if s is not None and s.is_active and s.kind == "llm":
                skills[n] = s.body
    clip = _reg_pbpaste_for_state()
    return {
        "ring": ring,
        "named": named,
        "skills": skills,
        "clip_preview": reg_preview(clip, 80) if clip.strip() else "",
        "last_preview": reg_preview(m.register_last, 80) if m.register_last.strip() else "",
        "composer": m.composer.to_dict(),
        "composer_spec": composer_spec_dict(),
    }


@app.post("/registers/exec")
async def registers_exec(req: RegisterExecRequest) -> dict[str, Any]:
    """Typed console line → parse + execute. See _registers_run_command
    for the response shape."""
    m = _models_or_500()
    return await _run_in_thread(lambda: _registers_run_command(m, req.command.strip()))


@app.post("/registers/press")
async def registers_press(req: RegisterPressRequest) -> dict[str, Any]:
    """One press on the global composer (deck key or webapp click).
    Response:

        in progress → {ok: true,  completed: false, composer, hint?}
        completed   → {ok: <exec ok>, completed: true, command,
                       exec: <full _registers_run_command dict>, composer}
        bad press   → {ok: false, error, composer}
    """
    from localai.registers import RegisterError

    m = _models_or_500()

    def _do() -> dict[str, Any]:
        snap = m.registers.snapshot()

        def _ring_is_empty(idx: int) -> bool:
            return not snap[idx].strip()

        try:
            if req.name is not None:
                m.composer.press(f"NAME:{req.name}", _ring_is_empty)
            if req.text is not None:
                m.composer.press(f"TEXT:{req.text}", _ring_is_empty)
            result = m.composer.press(req.token, _ring_is_empty)
        except RegisterError as exc:
            _emit(f"[registers] press {req.token!r} → error: {exc}")
            return {"ok": False, "error": str(exc), "composer": m.composer.to_dict()}
        if not result.completed:
            _emit(f"[registers] press {req.token!r} → {result.state.get('composed', '(idle)')}")
            resp: dict[str, Any] = {"ok": True, "completed": False, "composer": result.state}
            if result.hint:
                resp["hint"] = result.hint
            return resp
        _emit(f"[registers] press {req.token!r} → run {result.command!r}")
        exec_result = _registers_run_command(m, result.command or "")
        return {
            "ok": bool(exec_result.get("ok")),
            "completed": True,
            "command": result.command,
            "exec": exec_result,
            "composer": m.composer.to_dict(),
        }

    return await _run_in_thread(_do)


class TTSRequest(BaseModel):
    text: str


@app.post("/tts")
async def tts(req: TTSRequest) -> Response:
    m = _models_or_500()

    def _do() -> bytes:
        with m._tts_lock:
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav_file:
                m.tts._voice.synthesize_wav(req.text, wav_file)
            return buf.getvalue()

    audio = await _run_in_thread(_do)
    return Response(content=audio, media_type="audio/wav")
