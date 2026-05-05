"""Orchestrates dictation, assistant, and dispatch pipelines.

When `LOCALAI_SERVER` is set, STT/LLM/TTS calls are routed through that
HTTP server instead of loading models in-process — so the menu-bar app
and the server can share one set of weights instead of duplicating them
in RAM/VRAM. The shim classes in this module mirror the in-process
interfaces (`SpeechToText`, `LLMInference`, `TextToSpeech`) so the
pipeline code itself doesn't branch.
"""

from __future__ import annotations

import io
import logging
import re
import tempfile
import threading
import wave
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd

from localai import client
from localai.audio import AudioRecorder
from localai.client import get_server_url
from localai.config import AppConfig, ModelConfig
from localai.llm import LLMInference
from localai.stt import SpeechToText
from localai.textinsert import insert_text
from localai.timing import Phases, measure
from localai.tts import TextToSpeech

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], None]

# Sentence boundary for streaming TTS playback (matches tts.TextToSpeech).
_SENTENCE_END = re.compile(r"[.!?]\s")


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
    """Mirrors `LLMInference` but proxies to localai-server's /llm endpoint.

    Note: streaming is degraded — the HTTP /llm endpoint is non-streaming, so
    `generate_stream` yields the full response as one chunk. This loses the
    low-TTFT benefit of in-process llama.cpp streaming, but keeps the rest of
    the pipeline (sentence-buffered TTS) working unchanged.
    """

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
        # Signature mirrors the in-process `LLMInference.generate` so callers
        # (run_assistant, _classify_intent) can pass temperature=0 / smaller
        # max_tokens without branching on backend.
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

    def generate_stream(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        text = self.generate(prompt, system_prompt, max_tokens, temperature)
        if text:
            yield text

    @property
    def is_loaded(self) -> bool:
        # Server lazy-loads; consider available iff the local config (which
        # is shared with the server in our setup) declares an LLM.
        return bool(self._config.llm_model)


class _RemoteTTS:
    """Mirrors `TextToSpeech` but synthesizes via the server, plays locally."""

    def __init__(self, server_url: str, config: ModelConfig) -> None:
        self._server = server_url
        self._config = config

    def load(self) -> None:
        pass

    def speak(self, text: str) -> None:
        if not text.strip():
            return
        with measure("tts.synthesize", chars=len(text), backend="remote") as m:
            wav_bytes = client.tts_to_bytes(self._server, text)
            audio, sr = _decode_wav(wav_bytes)
            m["audio_s"] = round(len(audio) / sr, 2) if sr else 0.0
        with measure("tts.play", samples=len(audio)):
            sd.play(audio, samplerate=sr)
            sd.wait()

    def speak_streamed(self, text_chunks: Iterator[str]) -> None:
        # Same sentence-boundary logic as `tts.TextToSpeech.speak_streamed` —
        # when the upstream LLM is also remote (non-streaming), we get one
        # large chunk and synthesize the whole thing in one shot, which is
        # fine. When the upstream is in-process streaming, this still gives
        # incremental playback per sentence.
        buffer = ""
        for chunk in text_chunks:
            buffer += chunk
            match = _SENTENCE_END.search(buffer)
            if match:
                end_pos = match.end()
                sentence = buffer[:end_pos].strip()
                buffer = buffer[end_pos:]
                if sentence:
                    self.speak(sentence)
        remaining = buffer.strip()
        if remaining:
            self.speak(remaining)

    @property
    def is_loaded(self) -> bool:
        return bool(self._config.tts_model)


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
    """Manages the full dictation, assistant, and dispatch flows.

    Thread safety: a lock prevents concurrent pipeline runs.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.recorder = AudioRecorder(config.audio)
        self.server_url = get_server_url()
        if self.server_url:
            logger.info("Pipeline routing through server: %s", self.server_url)
            self.stt: SpeechToText | _RemoteSTT = _RemoteSTT(self.server_url, config.models)
            self.llm: LLMInference | _RemoteLLM = _RemoteLLM(self.server_url, config.models)
            self.tts: TextToSpeech | _RemoteTTS = _RemoteTTS(self.server_url, config.models)
        else:
            self.stt = SpeechToText(config.models)
            self.llm = LLMInference(config.models)
            self.tts = TextToSpeech(config.models)
        self._lock = threading.Lock()
        self._loading_complete = threading.Event()

    def load_models(self, on_status: StatusCallback | None = None) -> None:
        """Prepare models. In server mode, this is just a health check —
        the server eager-loads STT and lazy-loads LLM/TTS on first request,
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

        # Only load LLM/TTS if configured
        if self.config.models.llm_model:
            steps.append(("Loading LLM model...", self.llm.load))
        if self.config.models.tts_model:
            steps.append(("Loading TTS voice...", self.tts.load))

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

    def start_recording(self) -> None:
        """Start audio recording (called on hotkey press)."""
        if not self.recorder.is_recording:
            self.recorder.start()

    def run_dictation(self, on_status: StatusCallback | None = None) -> None:
        """Dictation pipeline: stop recording -> transcribe -> paste.

        Called on hotkey release, runs in a worker thread.
        """
        with self._lock:
            phases = Phases("dictation")
            if on_status:
                on_status("Transcribing...")

            with phases.step("stop_record") as m:
                audio = self.recorder.stop()
                m["samples"] = len(audio)
            if len(audio) == 0:
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            try:
                with phases.step("stt"):
                    text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                phases.finish()
                if on_status:
                    on_status("Error: transcription")
                return

            if text.strip():
                if on_status:
                    on_status("Typing...")
                with phases.step("insert", chars=len(text)):
                    insert_text(text)

            phases.finish()
            if on_status:
                on_status("Ready")

    def run_assistant(self, on_status: StatusCallback | None = None) -> None:
        """Assistant pipeline: stop recording -> transcribe -> LLM -> TTS.

        Called on hotkey release, runs in a worker thread.
        """
        with self._lock:
            phases = Phases("assistant")
            if on_status:
                on_status("Transcribing...")

            with phases.step("stop_record") as m:
                audio = self.recorder.stop()
                m["samples"] = len(audio)
            if len(audio) == 0:
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            try:
                with phases.step("stt"):
                    text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                phases.finish()
                if on_status:
                    on_status("Error: transcription")
                return

            if not text.strip():
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            logger.info(f"User said: {text}")

            if not self.llm.is_loaded:
                phases.finish()
                if on_status:
                    on_status("LLM not loaded")
                return

            if on_status:
                on_status("Thinking...")

            try:
                if self.tts.is_loaded:
                    # Stream LLM response into TTS sentence-by-sentence.
                    # Note: LLM generation and TTS playback overlap here, so the
                    # `llm_tts` step is wall-clock end-to-end (not the sum of parts).
                    # The inner llm.stream and tts.synthesize/play timings give the
                    # per-component breakdown.
                    if on_status:
                        on_status("Speaking...")
                    with phases.step("llm_tts"):
                        self.tts.speak_streamed(
                            self.llm.generate_stream(text, self.config.system_prompt)
                        )
                else:
                    with phases.step("llm"):
                        response = self.llm.generate(text, self.config.system_prompt)
                    logger.info(f"Assistant: {response}")
            except Exception:
                logger.exception("Assistant pipeline failed")
                phases.finish()
                if on_status:
                    on_status("Error: assistant")
                return

            phases.finish()
            if on_status:
                on_status("Ready")

    def run_dispatch(self, on_status: StatusCallback | None = None) -> None:
        """Dispatch pipeline: stop recording -> transcribe -> intent -> action.

        Same shape as the CLI pipeline (`localai-transcribe | localai-intent
        | localai-dispatch`) but in-process so it can be triggered from a
        hotkey without spawning subprocesses. Requires a configured LLM
        (either via the server or in-process) for intent classification.
        """
        with self._lock:
            phases = Phases("dispatch")
            if on_status:
                on_status("Transcribing...")

            with phases.step("stop_record") as m:
                audio = self.recorder.stop()
                m["samples"] = len(audio)
            if len(audio) == 0:
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            try:
                with phases.step("stt"):
                    text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                phases.finish()
                if on_status:
                    on_status("Error: transcription")
                return

            if not text.strip():
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            logger.info(f"User said: {text}")
            if on_status:
                on_status("Classifying...")

            try:
                with phases.step("intent"):
                    intent_data = self._classify_intent(text)
            except Exception:
                logger.exception("Intent classification failed")
                phases.finish()
                if on_status:
                    on_status("Error: intent")
                return

            intent_name = intent_data.get("intent", "unknown") or "unknown"
            params = intent_data.get("params", {}) or {}
            english = intent_data.get("english", text) or text
            logger.info(f"Intent: {intent_name} params={params}")

            if on_status:
                on_status(f"Dispatching: {intent_name}...")

            # Imported lazily so the dispatcher's logging side-effects (file
            # handler, etc.) don't run unless we actually use it.
            from localai.cli_dispatch import HANDLERS, _notify, handle_unknown

            try:
                with phases.step("dispatch", intent=intent_name):
                    handler = HANDLERS.get(intent_name)
                    if handler is None:
                        result = handle_unknown(intent_name, english)
                        phases.finish()
                        if on_status:
                            on_status(f"Unknown: {intent_name}")
                        return
                    result = handler(params)
            except Exception as exc:
                logger.exception("Dispatch failed")
                _notify("LocalAI: action failed", str(exc))
                phases.finish()
                if on_status:
                    on_status("Error: dispatch")
                return

            _notify("LocalAI", english or result)
            phases.finish()
            if on_status:
                on_status(f"Done: {intent_name}")

    def _classify_intent(self, text: str) -> dict:
        """Send `text` through the intent classifier and return the parsed
        JSON payload (`{intent, english, params}`). Routes through the server
        when available, falls back to the in-process LLM otherwise."""
        if self.server_url:
            return client.intent(self.server_url, text)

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
