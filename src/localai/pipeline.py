"""Orchestrates dictation and assistant pipelines."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from localai.audio import AudioRecorder
from localai.config import AppConfig
from localai.llm import LLMInference
from localai.stt import SpeechToText
from localai.textinsert import insert_text
from localai.tts import TextToSpeech

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], None]


class Pipeline:
    """Manages the full dictation and assistant flows.

    Thread safety: a lock prevents concurrent pipeline runs.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.recorder = AudioRecorder(config.audio)
        self.stt = SpeechToText(config.models)
        self.llm = LLMInference(config.models)
        self.tts = TextToSpeech(config.models)
        self._lock = threading.Lock()
        self._loading_complete = threading.Event()

    def load_models(self, on_status: StatusCallback | None = None) -> None:
        """Load all models. Should be called from a background thread."""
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
            if on_status:
                on_status("Transcribing...")

            audio = self.recorder.stop()
            if len(audio) == 0:
                if on_status:
                    on_status("Ready")
                return

            try:
                text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                if on_status:
                    on_status("Error: transcription")
                return

            if text.strip():
                if on_status:
                    on_status("Typing...")
                insert_text(text)

            if on_status:
                on_status("Ready")

    def run_assistant(self, on_status: StatusCallback | None = None) -> None:
        """Assistant pipeline: stop recording -> transcribe -> LLM -> TTS.

        Called on hotkey release, runs in a worker thread.
        """
        with self._lock:
            if on_status:
                on_status("Transcribing...")

            audio = self.recorder.stop()
            if len(audio) == 0:
                if on_status:
                    on_status("Ready")
                return

            try:
                text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                if on_status:
                    on_status("Error: transcription")
                return

            if not text.strip():
                if on_status:
                    on_status("Ready")
                return

            logger.info(f"User said: {text}")

            if not self.llm.is_loaded:
                if on_status:
                    on_status("LLM not loaded")
                return

            if on_status:
                on_status("Thinking...")

            try:
                if self.tts.is_loaded:
                    # Stream LLM response into TTS sentence-by-sentence
                    if on_status:
                        on_status("Speaking...")
                    self.tts.speak_streamed(
                        self.llm.generate_stream(text, self.config.system_prompt)
                    )
                else:
                    # No TTS — just generate and log
                    response = self.llm.generate(text, self.config.system_prompt)
                    logger.info(f"Assistant: {response}")
            except Exception:
                logger.exception("Assistant pipeline failed")
                if on_status:
                    on_status("Error: assistant")
                return

            if on_status:
                on_status("Ready")

    @property
    def is_ready(self) -> bool:
        return self._loading_complete.is_set()
