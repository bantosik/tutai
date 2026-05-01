"""Speech-to-text. Public `SpeechToText` dispatches to a backend.

Backends:
- "faster" → faster-whisper (CPU int8). Default. Cross-platform.
- "mlx"    → mlx-whisper (Apple Silicon Metal + ANE via MLX). Faster on M-series.

Pick via `models.whisper_backend` in config (default "faster"). Both backends
implement the same `load() / transcribe() / transcribe_with_segments()` interface
and emit `[timing] stt.load` and `[timing] stt.transcribe` lines tagged with
`backend=<name>` so you can A/B them on the same audio.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from localai.config import ModelConfig
from localai.timing import measure


class _FasterBackend:
    """faster-whisper (CPU int8). The original backend."""

    name = "faster"

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._model = None

    def load(self) -> None:
        from faster_whisper import WhisperModel

        with measure("stt.load", model=self._config.whisper_model, backend=self.name):
            self._model = WhisperModel(
                self._config.whisper_model,
                device="cpu",
                compute_type="int8",
            )

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")
        if isinstance(audio, Path):
            audio = str(audio)
        with measure("stt.transcribe", backend=self.name) as m:
            segments, info = self._model.transcribe(
                audio,
                beam_size=5,
                language=self._config.whisper_language,
                vad_filter=True,
            )
            seg_list = list(segments)
            text = " ".join(seg.text for seg in seg_list).strip()
            m["chars"] = len(text)
            m["segments"] = len(seg_list)
            if getattr(info, "duration", None):
                m["audio_s"] = round(info.duration, 2)
        return text

    def transcribe_with_segments(self, audio: np.ndarray | str | Path) -> list[dict]:
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")
        if isinstance(audio, Path):
            audio = str(audio)
        with measure("stt.transcribe", backend=self.name) as m:
            segments, info = self._model.transcribe(
                audio,
                beam_size=5,
                language=self._config.whisper_language,
                vad_filter=True,
            )
            out = [
                {"start": seg.start, "end": seg.end, "text": seg.text.strip()}
                for seg in segments
            ]
            m["segments"] = len(out)
            if getattr(info, "duration", None):
                m["audio_s"] = round(info.duration, 2)
        return out

    @property
    def is_loaded(self) -> bool:
        return self._model is not None


class SpeechToText:
    """Public interface. Dispatches to the configured backend."""

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        backend_name = (getattr(config, "whisper_backend", "faster") or "faster").lower()
        if backend_name == "mlx":
            # Imported lazily so faster-whisper users don't pay the mlx import cost.
            from localai.stt_mlx import MlxBackend
            self._impl = MlxBackend(config)
        elif backend_name == "faster":
            self._impl = _FasterBackend(config)
        else:
            raise ValueError(
                f"Unknown whisper_backend {backend_name!r}; expected 'faster' or 'mlx'"
            )

    @property
    def backend(self) -> str:
        return self._impl.name

    def load(self) -> None:
        self._impl.load()

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        # Empty-array guard — both backends would otherwise hit the spectrogram
        # path with zero-length input and either crash or do useless work.
        if isinstance(audio, np.ndarray) and len(audio) == 0:
            return ""
        return self._impl.transcribe(audio)

    def transcribe_with_segments(self, audio: np.ndarray | str | Path) -> list[dict]:
        if isinstance(audio, np.ndarray) and len(audio) == 0:
            return []
        return self._impl.transcribe_with_segments(audio)

    @property
    def is_loaded(self) -> bool:
        return self._impl.is_loaded
