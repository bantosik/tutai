"""Text-to-speech using Piper TTS."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import sounddevice as sd

from tutai.config import ModelConfig
from tutai.timing import measure

# Sentence-ending pattern for streaming TTS
_SENTENCE_END = re.compile(r"[.!?]\s")


class TextToSpeech:
    """Wrapper around Piper TTS for local speech synthesis."""

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._voice = None
        self._sample_rate: int = 22050  # Piper default

    def load(self) -> None:
        """Load the Piper voice model."""
        if not self._config.tts_model:
            raise RuntimeError("No TTS model path configured. Set models.tts_model in config.")

        try:
            from piper_tts import PiperVoice  # pyright: ignore[reportMissingImports]
        except ImportError:  # piper-tts releases that still name the package `piper`
            from piper import PiperVoice  # pyright: ignore[reportMissingImports]

        model_path = str(Path(self._config.tts_model).expanduser())
        config_path = (
            str(Path(self._config.tts_config).expanduser()) if self._config.tts_config else None
        )
        with measure("tts.load", model=Path(model_path).name):
            self._voice = PiperVoice.load(model_path, config_path=config_path)
            self._sample_rate = self._voice.config.sample_rate

    def speak(self, text: str) -> None:
        """Synthesize text and play through the default audio output."""
        if self._voice is None:
            raise RuntimeError("Voice not loaded. Call load() first.")

        with measure("tts.synthesize", chars=len(text)) as m:
            # Newer Piper API: synthesize() yields AudioChunk objects
            chunks = list(self._voice.synthesize(text))
            if not chunks:
                return
            audio = np.concatenate([c.audio_int16_array for c in chunks])
            sr = chunks[0].sample_rate
            m["audio_s"] = round(len(audio) / sr, 2)

        with measure("tts.play", samples=len(audio)):
            sd.play(audio, samplerate=sr)
            sd.wait()

    def speak_streamed(self, text_chunks: Iterator[str]) -> None:
        """Accept an iterator of text chunks (e.g. from LLM streaming),
        buffer until sentence boundary, then synthesize and play each sentence.

        This allows low-latency audio while the LLM is still generating.
        """
        if self._voice is None:
            raise RuntimeError("Voice not loaded. Call load() first.")

        buffer = ""
        for chunk in text_chunks:
            buffer += chunk
            # Check for sentence boundary
            match = _SENTENCE_END.search(buffer)
            if match:
                # Split at sentence boundary
                end_pos = match.end()
                sentence = buffer[:end_pos].strip()
                buffer = buffer[end_pos:]
                if sentence:
                    self.speak(sentence)

        # Speak any remaining text
        remaining = buffer.strip()
        if remaining:
            self.speak(remaining)

    @property
    def is_loaded(self) -> bool:
        return self._voice is not None
