"""mlx-whisper backend for SpeechToText.

mlx-whisper runs Whisper on Apple Silicon via MLX (Metal + ANE), typically
3-5× faster than faster-whisper's CPU int8 path on M-series chips. Uses the
same OpenAI Whisper model family (distilled MLX-converted weights live at
`mlx-community/whisper-*` on Hugging Face).

Caching: `mlx_whisper.transcribe()` uses a single-slot class cache
(`ModelHolder`) keyed by `path_or_hf_repo`. We pre-warm it in `load()` so the
first transcribe call doesn't pay the model-load cost. Switching `whisper_model`
in config will silently re-load on next transcribe (cache miss).

Model name resolution: a bare name like `small` → `mlx-community/whisper-small`.
A name containing a `/` is treated as an explicit HF repo and used as-is, so
you can pin a specific quantized variant (e.g. `mlx-community/whisper-large-v3-q4`).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from localai.config import ModelConfig
from localai.timing import measure


def _resolve_repo(model_name: str) -> str:
    """Map a short Whisper model name to its mlx-community HF repo.

    Convention on Hugging Face is `mlx-community/whisper-<name>-mlx` for
    fp16 (e.g. `whisper-small-mlx`, `whisper-large-v3-mlx`). Quantized
    variants live under suffixes like `-mlx-4bit`, `-mlx-q4`, `-mlx-8bit`.
    Anything containing `/` is treated as an explicit HF repo and used as-is,
    so you can pin one of those quantized variants directly in config.
    """
    return model_name if "/" in model_name else f"mlx-community/whisper-{model_name}-mlx"


class MlxBackend:
    """mlx-whisper backend (Apple Silicon)."""

    name = "mlx"

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._repo = _resolve_repo(config.whisper_model)
        self._loaded = False

    def load(self) -> None:
        # Pre-populate the single-slot ModelHolder cache used by
        # mlx_whisper.transcribe(), so the first inference call is warm.
        # We match the dtype that transcribe() defaults to (fp16) — otherwise
        # the cache check passes but a re-load might still happen on first call.
        import mlx.core as mx
        from mlx_whisper.load_models import load_model
        from mlx_whisper.transcribe import ModelHolder

        with measure("stt.load", model=self._config.whisper_model, backend=self.name, repo=self._repo):
            ModelHolder.model = load_model(self._repo, dtype=mx.float16)
            ModelHolder.model_path = self._repo
        self._loaded = True

    def _kwargs(self) -> dict:
        kw: dict = {"path_or_hf_repo": self._repo}
        if self._config.whisper_language:
            kw["language"] = self._config.whisper_language
        return kw

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        if not self._loaded:
            raise RuntimeError("Model not loaded. Call load() first.")
        import mlx_whisper

        if isinstance(audio, Path):
            audio = str(audio)

        with measure("stt.transcribe", backend=self.name) as m:
            result = mlx_whisper.transcribe(audio, **self._kwargs())
            text = (result.get("text") or "").strip()
            segments = result.get("segments") or []
            m["chars"] = len(text)
            m["segments"] = len(segments)
            if segments:
                m["audio_s"] = round(float(segments[-1].get("end", 0.0)), 2)
        return text

    def transcribe_with_segments(self, audio: np.ndarray | str | Path) -> list[dict]:
        if not self._loaded:
            raise RuntimeError("Model not loaded. Call load() first.")
        import mlx_whisper

        if isinstance(audio, Path):
            audio = str(audio)

        with measure("stt.transcribe", backend=self.name) as m:
            result = mlx_whisper.transcribe(audio, **self._kwargs())
            segments = result.get("segments") or []
            out = [
                {
                    "start": float(s.get("start", 0.0)),
                    "end": float(s.get("end", 0.0)),
                    "text": (s.get("text") or "").strip(),
                }
                for s in segments
            ]
            m["segments"] = len(out)
            if out:
                m["audio_s"] = round(out[-1]["end"], 2)
        return out

    @property
    def is_loaded(self) -> bool:
        return self._loaded
