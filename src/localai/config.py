"""Configuration management for LocalAI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class HotkeyConfig:
    dictation: str = "<cmd>+<shift>+d"
    assistant: str = "<cmd>+<shift>+a"
    dispatch: str = "<cmd>+<shift>+s"


@dataclass
class ModelConfig:
    whisper_model: str = "base"
    whisper_language: str | None = None  # None = auto-detect
    # Backend for Whisper: "faster" (faster-whisper, CPU int8) or "mlx"
    # (mlx-whisper, Apple Silicon Metal/ANE). Default keeps existing behaviour.
    whisper_backend: str = "faster"
    # Backend for LLM: "local" (llama-cpp-python, GGUF + Metal) or "remote"
    # (HTTP delegation to an OpenAI-compatible server — current project
    # default points at llama.cpp's `llama-server` on :8080 with
    # `--cache-reuse 256`; oMLX is an alternative). Remote unlocks KV-cache
    # reuse across requests, which is a big win for /intent where the same
    # long system prompt is sent every time.
    llm_backend: str = "local"
    llm_model: str = ""
    llm_n_gpu_layers: int = -1  # -1 = offload all layers to Metal
    llm_context_length: int = 4096
    # Remote-backend overrides. Empty values trigger env-var lookup
    # (LOCALAI_LLM_URL / _API_KEY / _MODEL), then auto-discovery of a local
    # oMLX install via `~/.omlx/settings.json` as a fallback. Set explicitly
    # here when pointing at llama-server, vLLM, or a remote machine.
    llm_remote_url: str = ""
    llm_remote_api_key: str = ""
    llm_remote_model: str = ""
    tts_model: str = ""
    tts_config: str = ""


@dataclass
class AudioConfig:
    sample_rate: int = 16000
    channels: int = 1
    vad_threshold: float = 0.5
    silence_duration: float = 1.5  # seconds of silence to auto-stop
    max_duration: float = 30.0


@dataclass
class AppConfig:
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    models: ModelConfig = field(default_factory=ModelConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    models_dir: str = "~/.local/share/localai/models"
    system_prompt: str = "You are a helpful assistant. Be concise."


def _merge_dict(base: dict, override: dict) -> dict:
    """Recursively merge override into base."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _merge_dict(base[key], value)
        else:
            base[key] = value
    return base


def _dict_to_config(data: dict) -> AppConfig:
    """Convert a flat/nested dict to AppConfig."""
    hotkeys = HotkeyConfig(**data.get("hotkeys", {}))
    models = ModelConfig(**data.get("models", {}))
    audio = AudioConfig(**data.get("audio", {}))
    return AppConfig(
        hotkeys=hotkeys,
        models=models,
        audio=audio,
        models_dir=data.get("models_dir", AppConfig.models_dir),
        system_prompt=data.get("system_prompt", AppConfig.system_prompt),
    )


def get_config_path() -> Path:
    return Path(os.environ.get("LOCALAI_CONFIG", "~/.config/localai/config.yaml")).expanduser()


def load_config() -> AppConfig:
    """Load configuration from YAML file, falling back to defaults."""
    config_path = get_config_path()
    if config_path.exists():
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
        return _dict_to_config(data)
    return AppConfig()


def get_models_dir(config: AppConfig) -> Path:
    """Return the resolved models directory, creating it if needed."""
    models_dir = Path(config.models_dir).expanduser()
    models_dir.mkdir(parents=True, exist_ok=True)
    return models_dir
