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
from contextlib import asynccontextmanager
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
from localai.tts import TextToSpeech

logger = logging.getLogger("localai.server")


# ─── Lazily-loaded model singletons ──────────────────────────────────────

class _Models:
    """Holds singletons of each model. Each has its own lock so calls
    against different model types can run concurrently, but calls against
    the same model type serialize."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._stt: SpeechToText | None = None
        self._llm: LLMInference | None = None
        self._tts: TextToSpeech | None = None
        self._stt_lock = threading.Lock()
        self._llm_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._stt_load_lock = threading.Lock()
        self._llm_load_lock = threading.Lock()
        self._tts_load_lock = threading.Lock()

    @property
    def stt(self) -> SpeechToText:
        if self._stt is None:
            with self._stt_load_lock:
                if self._stt is None:
                    logger.info("Loading Whisper model (%s)...", self.config.models.whisper_model)
                    s = SpeechToText(self.config.models)
                    s.load()
                    self._stt = s
                    logger.info("Whisper loaded.")
        return self._stt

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

    def status(self) -> dict[str, bool]:
        return {
            "whisper": self._stt is not None,
            "llm": self._llm is not None,
            "tts": self._tts is not None,
        }


_models: _Models | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: build the model holder. Models load lazily on first request."""
    global _models
    config = load_config()
    _models = _Models(config)
    logger.info("LocalAI server ready. Models will load on first request.")
    yield
    logger.info("Shutting down.")


app = FastAPI(title="LocalAI", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def timing_middleware(request: Request, call_next):
    """Time every request, log it, and surface the total in `X-Timing-Total`.
    Per-model timings (stt/llm/tts) are emitted separately by `localai.timing`."""
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - t0
    response.headers["X-Timing-Total"] = f"{elapsed:.3f}s"
    logger.info(
        "[timing] http %s %s %.3fs status=%s",
        request.method, request.url.path, elapsed, response.status_code,
    )
    return response


# ─── Helpers ──────────────────────────────────────────────────────────────

def _models_or_500() -> _Models:
    if _models is None:
        raise HTTPException(503, "Server still initializing")
    return _models


async def _run_in_thread(func, *args, **kwargs):
    """Offload blocking model calls to a worker thread so we don't block the loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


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
) -> dict[str, Any]:
    m = _models_or_500()
    suffix = Path(audio.filename or "").suffix or ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await audio.read())
        tmp_path = tmp.name

    def _do() -> str:
        with m._stt_lock:
            stt = m.stt
            # Apply per-request language override
            saved = stt._config.whisper_language
            try:
                if language is not None:
                    stt._config.whisper_language = language or None
                return stt.transcribe(tmp_path)
            finally:
                stt._config.whisper_language = saved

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
