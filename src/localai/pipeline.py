"""Wake-word voice dispatch pipeline.

When `LOCALAI_SERVER` is set, STT and LLM (used for intent classification)
are routed through that HTTP server instead of loading models in-process —
so the menu-bar app and the server can share one set of weights instead of
duplicating them in RAM/VRAM. The shim classes mirror the in-process
interfaces (`SpeechToText`, `LLMInference`) so the pipeline code itself
doesn't branch.
"""

from __future__ import annotations

import io
import logging
import re
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np


# Pre-LLM shortcut for the most common intent: opening an app. Matches a
# leading opening verb (PL+EN) followed by the app name. Sub-millisecond
# decision; saves the full intent_fast round-trip (~1.5–4s) for a class of
# commands that don't need any reasoning.
_OPEN_APP_RE = re.compile(
    r"""^\s*
        (?:otwórz|otworz|uruchom|włącz|wlacz|otwiera|open|launch|start|run)
        \s+
        (?:(?:the|aplikację|aplikacje|app)\s+)?
        (.+?)
        (?:\s+(?:app|aplikację|aplikacje))?
        \s*[.!?]?\s*$""",
    re.IGNORECASE | re.VERBOSE,
)


def _open_app_shortcut(text: str) -> dict | None:
    """Try a regex-only open_app classification. Returns the intent dict
    if the input clearly looks like "<verb> <app>", else None.

    Misfires (e.g. "Otwórz drzwi") are tolerated — the dispatcher's existing
    bundle-id lookup + Spotlight fallback rejects unknown apps with a user
    notification, same way it would handle a Whisper typo today."""
    m = _OPEN_APP_RE.match(text)
    if m is None:
        return None
    app_name = m.group(1).strip()
    if not app_name:
        return None
    return {
        "intent": "open_app",
        "english": f"Open {app_name}",
        "params": {"app_name": app_name},
    }

from localai import client
from localai.client import get_server_url
from localai.config import AppConfig, ModelConfig
from localai.datalog import DataLoggerProtocol, NullLogger
from localai.llm import LLMInference
from localai.stt import SpeechToText
from localai.timing import Phases, measure

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], None]


# ─── Remote shims (used when LOCALAI_SERVER is set) ──────────────────────


class _RemoteSTT:
    """Mirrors `SpeechToText` but ships audio to localai-server."""

    def __init__(self, server_url: str, config: ModelConfig) -> None:
        self._server = server_url
        self._config = config

    def load(self) -> None:
        # Server eager-loads on its own; nothing to do here.
        pass

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        if isinstance(audio, np.ndarray):
            if len(audio) == 0:
                return ""
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                path = tmp.name
            try:
                _write_wav(path, audio, sample_rate=16000)
                with measure("stt.transcribe", backend="remote") as m:
                    text = client.transcribe(
                        self._server,
                        path,
                        language=self._config.whisper_language,
                    )
                    m["chars"] = len(text)
                return text
            finally:
                Path(path).unlink(missing_ok=True)
        else:
            with measure("stt.transcribe", backend="remote") as m:
                text = client.transcribe(
                    self._server, audio, language=self._config.whisper_language
                )
                m["chars"] = len(text)
            return text

    @property
    def is_loaded(self) -> bool:
        return True


class _RemoteLLM:
    """Mirrors `LLMInference` but proxies to localai-server's /llm endpoint."""

    def __init__(self, server_url: str, config: ModelConfig) -> None:
        self._server = server_url
        self._config = config

    def load(self) -> None:
        pass

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> str:
        with measure("llm.generate", backend="remote") as m:
            text = client.llm(
                self._server,
                prompt,
                system=system_prompt or None,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            m["chars"] = len(text)
        return text

    @property
    def is_loaded(self) -> bool:
        return bool(self._config.llm_model)


def _write_wav(path: str, audio: np.ndarray, sample_rate: int) -> None:
    """Persist a float32 mono numpy array as a 16-bit PCM WAV."""
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())


def _decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """Decode 16-bit PCM WAV bytes into (float32 array, sample_rate)."""
    with wave.open(io.BytesIO(data), "rb") as wav:
        sr = wav.getframerate()
        n = wav.getnframes()
        raw = wav.readframes(n)
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return audio, sr


# ─── Pipeline ─────────────────────────────────────────────────────────────


class Pipeline:
    """STT → intent classification → dispatch on a pre-recorded audio buffer.

    Audio capture lives in `WakeListener`; this class only handles what
    happens after a complete utterance is in hand.
    """

    def __init__(
        self, config: AppConfig, data_logger: DataLoggerProtocol | None = None
    ) -> None:
        self.config = config
        self.server_url = get_server_url()
        if self.server_url:
            logger.info("Pipeline routing through server: %s", self.server_url)
            self.stt: SpeechToText | _RemoteSTT = _RemoteSTT(self.server_url, config.models)
            self.llm: LLMInference | _RemoteLLM = _RemoteLLM(self.server_url, config.models)
        else:
            self.stt = SpeechToText(config.models)
            self.llm = LLMInference(config.models)
        self._lock = threading.Lock()
        self._loading_complete = threading.Event()
        self._datalog = data_logger or NullLogger()

    def load_models(self, on_status: StatusCallback | None = None) -> None:
        """Prepare models. In server mode, this is just a health check —
        the server eager-loads STT and lazy-loads LLM on first request,
        so we don't block the menu bar on big model files. In-process mode
        loads everything up-front."""
        if self.server_url:
            if on_status:
                on_status(f"Connecting to {self.server_url}...")
            try:
                client.health(self.server_url)
            except Exception as exc:
                logger.exception("Server health check failed")
                if on_status:
                    on_status(f"Error: server unreachable ({exc})")
                return
            self._loading_complete.set()
            if on_status:
                on_status("Ready (server)")
            return

        steps: list[tuple[str, Callable[[], None]]] = [
            ("Loading Whisper model...", self.stt.load),
        ]
        if self.config.models.llm_model:
            steps.append(("Loading LLM model...", self.llm.load))

        for msg, loader in steps:
            if on_status:
                on_status(msg)
            try:
                loader()
            except Exception:
                logger.exception(f"Failed: {msg}")
                if on_status:
                    on_status(f"Error: {msg}")
                return

        self._loading_complete.set()
        if on_status:
            on_status("Ready")

    def process_command(
        self,
        audio: np.ndarray,
        on_status: StatusCallback | None = None,
        uid: int = -1,
    ) -> None:
        """STT → intent → dispatch on a pre-captured float32 audio buffer.

        `uid` is the per-utterance id minted by WakeListener; it joins
        all data-log events for this command. Pass -1 (default) to skip
        data logging for ad-hoc calls.
        """
        with self._lock:
            phases = Phases("dispatch")

            if len(audio) == 0:
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            if on_status:
                on_status("Transcribing...")

            stt_t0 = time.monotonic()
            try:
                with phases.step("stt"):
                    text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                phases.finish()
                if on_status:
                    on_status("Error: transcription")
                return
            stt_ms = (time.monotonic() - stt_t0) * 1000.0
            self._datalog.stt(
                uid=uid, text=text, duration_ms=stt_ms,
                backend="remote" if self.server_url else "local",
            )

            if not text.strip():
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            logger.info(f"User said: {text}")
            if on_status:
                on_status("Classifying...")

            intent_t0 = time.monotonic()
            try:
                with phases.step("intent"):
                    intent_data, intent_path = self._classify_intent_with_path(text)
            except Exception:
                logger.exception("Intent classification failed")
                phases.finish()
                if on_status:
                    on_status("Error: intent")
                return
            intent_ms = (time.monotonic() - intent_t0) * 1000.0

            intent_name = intent_data.get("intent", "unknown") or "unknown"
            params = intent_data.get("params", {}) or {}
            english = intent_data.get("english", text) or text
            logger.info(f"Intent: {intent_name} params={params}")
            self._datalog.intent(
                uid=uid, text=text, intent=intent_name, english=english,
                params=params, path=intent_path, duration_ms=intent_ms,
            )

            if on_status:
                on_status(f"Dispatching: {intent_name}...")

            # Imported lazily so the dispatcher's logging side-effects (file
            # handler, etc.) don't run unless we actually use it.
            from localai.cli_dispatch import HANDLERS, _notify, handle_unknown

            dispatch_t0 = time.monotonic()
            try:
                with phases.step("dispatch", intent=intent_name):
                    handler = HANDLERS.get(intent_name)
                    if handler is None:
                        handle_unknown(intent_name, english)
                        phases.finish()
                        self._datalog.dispatch(
                            uid=uid, intent=intent_name, ok=False,
                            result=f"unknown intent: {intent_name}",
                            duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                        )
                        if on_status:
                            on_status(f"Unknown: {intent_name}")
                        return
                    result = handler(params)
            except Exception as exc:
                logger.exception("Dispatch failed")
                _notify("LocalAI: action failed", str(exc))
                phases.finish()
                self._datalog.dispatch(
                    uid=uid, intent=intent_name, ok=False, result=str(exc),
                    duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                )
                if on_status:
                    on_status("Error: dispatch")
                return

            _notify("LocalAI", english or result)
            self._datalog.dispatch(
                uid=uid, intent=intent_name, ok=True, result=str(result),
                duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
            )
            phases.finish()
            if on_status:
                on_status(f"Done: {intent_name}")

    def _classify_intent_with_path(self, text: str) -> tuple[dict, str]:
        """Like `_classify_intent` but also returns the routing path used —
        "shortcut" when the regex caught it, "server" when we hit
        /intent_fast, "local" when we ran the in-process LLM. Used by the
        data logger to track classification quality per path."""
        shortcut = _open_app_shortcut(text)
        if shortcut is not None:
            logger.info("intent shortcut: open_app app_name=%r", shortcut["params"]["app_name"])
            return shortcut, "shortcut"

        if self.server_url:
            return client.intent_fast(self.server_url, text), "server"

        return self._classify_intent_local(text), "local"

    def _classify_intent(self, text: str) -> dict:
        """Backwards-compat wrapper used by external callers. Drops the path."""
        data, _ = self._classify_intent_with_path(text)
        return data

    def _classify_intent_local(self, text: str) -> dict:

        # Local fallback — go through the LLMInference wrapper so the backend
        # dispatcher (local/remote) is honoured. Uses the same date-in-user-message
        # convention as server.py /intent so the system prompt stays cacheable
        # for KV-cache-aware backends.
        from localai.cli_intent import INTENT_SYSTEM_PROMPT, _parse_json

        if not self.llm.is_loaded:
            raise RuntimeError("LLM not loaded — needed for intent classification")
        now = datetime.now().astimezone()
        date_context = (
            f"[Context — current date/time for relative expressions: {now.isoformat()}]\n\n"
        )
        raw = self.llm.generate(
            prompt=date_context + text,
            system_prompt=INTENT_SYSTEM_PROMPT,
            max_tokens=400,
            temperature=0.0,
        )
        try:
            data = _parse_json(raw)
        except ValueError:
            data = {"intent": "unknown", "english": text, "params": {}}
        data.setdefault("intent", "unknown")
        data.setdefault("english", text)
        data.setdefault("params", {})
        return data

    @property
    def is_ready(self) -> bool:
        return self._loading_complete.is_set()
