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
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from localai.cli_intent import INTENT_SYSTEM_PROMPT
from localai.config import AppConfig, load_config
from localai.llm import LLMInference
from localai.ocr import recognize_text
from localai.stt import SpeechToText
from localai.timing import _emit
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

    def status(self) -> dict[str, Any]:
        return {
            "whisper": [{"backend": k[0], "model": k[1]} for k in self._stt_variants],
            "llm": self._llm is not None,
            "tts": self._tts is not None,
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: build the model holder, then eager-load Whisper on the
    inference thread so /health responds immediately while STT warms up.
    LLM and TTS stay lazy (they're bigger and not always needed)."""
    global _models
    config = load_config()
    _models = _Models(config)
    logger.info("LocalAI server ready. Eager-loading Whisper in background...")

    def _eager_stt() -> None:
        try:
            _models.get_stt()  # uses config defaults; loads + emits stt.load timing
        except Exception:
            logger.exception("Eager-load Whisper failed; will retry on first request")

    # Submit on the same executor inference uses — keeps MLX's per-thread
    # GPU stream consistent between load and later transcribe calls.
    _inference_executor.submit(_eager_stt)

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


@app.post("/llm")
async def llm(req: LLMRequest) -> dict[str, Any]:
    m = _models_or_500()

    def _do() -> str:
        with m._llm_lock:
            messages = []
            if req.system:
                messages.append({"role": "system", "content": req.system})
            messages.append({"role": "user", "content": req.prompt})
            response = m.llm._model.create_chat_completion(
                messages=messages,
                max_tokens=req.max_tokens,
                temperature=req.temperature,
            )
            return response["choices"][0]["message"]["content"]

    text = await _run_in_thread(_do)
    return {"text": text}


class IntentRequest(BaseModel):
    text: str
    system: str | None = None  # override default intent system prompt


@app.post("/intent")
async def intent(req: IntentRequest) -> dict[str, Any]:
    m = _models_or_500()

    # Inject current date so reminders/calendar timestamps are correct
    now = datetime.now().astimezone()
    date_context = (
        f"\n\nCurrent date and time (use this for relative times): {now.isoformat()}\n"
    )
    system_prompt = (req.system or INTENT_SYSTEM_PROMPT) + date_context

    def _do() -> str:
        with m._llm_lock:
            response = m.llm._model.create_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": req.text},
                ],
                max_tokens=400,
                temperature=0.0,
            )
            return response["choices"][0]["message"]["content"]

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
