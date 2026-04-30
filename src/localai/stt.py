"""Speech-to-text using faster-whisper."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from localai.config import ModelConfig


class SpeechToText:
    """Wrapper around faster-whisper for local speech transcription."""

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._model = None

    def load(self) -> None:
        """Load the faster-whisper model."""
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            self._config.whisper_model,
            device="cpu",
            compute_type="int8",
        )

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        """Transcribe audio to text.

        Args:
            audio: A float32 numpy array (16kHz mono) or a path to an
                audio/video file (anything PyAV can decode: m4a, mp3, wav,
                mp4, mov, etc.).

        Returns:
            Transcribed text string.
        """
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        # Convert Path to str — faster-whisper accepts str paths
        if isinstance(audio, Path):
            audio = str(audio)
        elif isinstance(audio, np.ndarray) and len(audio) == 0:
            return ""

        segments, _info = self._model.transcribe(
            audio,
            beam_size=5,
            language=self._config.whisper_language,  # None = auto-detect
            vad_filter=True,
        )
        return " ".join(seg.text for seg in segments).strip()

    def transcribe_with_segments(self, audio: np.ndarray | str | Path) -> list[dict]:
        """Transcribe and return segments with timestamps."""
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        if isinstance(audio, Path):
            audio = str(audio)

        segments, info = self._model.transcribe(
            audio,
            beam_size=5,
            language=self._config.whisper_language,
            vad_filter=True,
        )
        return [
            {"start": seg.start, "end": seg.end, "text": seg.text.strip()}
            for seg in segments
        ]

    @property
    def is_loaded(self) -> bool:
        return self._model is not None
