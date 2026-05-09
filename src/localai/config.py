"""Configuration management for LocalAI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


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
    # Small model used by /intent_fast for simple-intent classification +
    # structured-output param extraction. Resolved against the same remote
    # URL/API key as `llm_remote_model`. Empty = no fast path; everything
    # routes through the slower 32B /intent.
    llm_intent_fast_model: str = ""
    # Anthropic Messages API — opt-in cloud backend for skills marked
    # `backend: haiku` in their frontmatter. Key resolution:
    # LOCALAI_ANTHROPIC_KEY env > ANTHROPIC_API_KEY env > this field.
    # Default model id used when a skill's `backend:` resolves to "haiku".
    # Stored as plain text in config — for LaunchAgent production, prefer
    # the env-var path via the plist EnvironmentVariables block.
    anthropic_api_key: str = ""
    llm_haiku_model: str = "claude-haiku-4-5"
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
class WakeConfig:
    """Always-on wake-word listener settings."""

    word: str = "hey_jarvis"
    # 0.3 is permissive — openWakeWord's pre-trained models score lower for
    # non-American-English pronunciation, so the published 0.5 cuts off
    # legitimate fires. Raise toward 0.5+ if you hit false triggers.
    threshold: float = 0.3
    # End the command capture after this much continuous silence (post-voice).
    # Trade-off: lower = snappier finalize, but mid-sentence stutters/breaths
    # truncate the utterance. 1.2s tolerates natural pauses without making
    # short commands feel laggy.
    silence_duration: float = 1.2
    # Hard cap on a single command capture, regardless of VAD. Acts as a
    # safety net when the dictation mid-flight regex misses (e.g. Whisper
    # mishears "Dyktuj" on a 1.5s prefix as "Duktuj") — without it the
    # user gets a 12s truncated capture for what should have been a long
    # dictation. 30s is generous enough that those misses still produce
    # usable output, but tight enough that an accidental wake-fire on
    # ambient speech doesn't run for minutes.
    max_command_duration: float = 30.0


@dataclass
class DataLoggingConfig:
    """Append-only data capture for future model training/fine-tuning.

    Off by default. When on, every voice-pipeline event (wake fire, command
    capture, STT, intent, dispatch) lands in `events.jsonl` and the captured
    audio is saved as a WAV under `audio/`. Stays entirely local.
    """

    enabled: bool = False
    dir: str = "~/.local/share/localai/data"
    save_audio: bool = True
    # Files older than this are pruned on app start. 0 = never prune.
    retention_days: int = 30


@dataclass
class FeedbackConfig:
    """Audio cues for pipeline state changes.

    Four events:
      - `sound_capture_start`: wake fired, capture begun. The "I heard
        you, recording now" cue.
      - `sound_capture_end`:   silence/timeout, audio captured. The "got
        it, processing now" cue.
      - `sound_done`:          dispatch finished successfully. Skills
        whose `output:` includes `speak` suppress this — their spoken
        response is itself the completion signal.
      - `sound_error`:         STT/intent/dispatch failure.
    Empty path = silent for that event.
    """

    sound_capture_start: str = "/System/Library/Sounds/Tink.aiff"
    sound_capture_end: str = "/System/Library/Sounds/Bottle.aiff"
    sound_done: str = "/System/Library/Sounds/Pop.aiff"
    sound_error: str = "/System/Library/Sounds/Basso.aiff"


@dataclass
class AppConfig:
    models: ModelConfig = field(default_factory=ModelConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    wake: WakeConfig = field(default_factory=WakeConfig)
    data_logging: DataLoggingConfig = field(default_factory=DataLoggingConfig)
    feedback: FeedbackConfig = field(default_factory=FeedbackConfig)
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
    models = ModelConfig(**data.get("models", {}))
    audio = AudioConfig(**data.get("audio", {}))
    wake = WakeConfig(**data.get("wake", {}))
    data_logging = DataLoggingConfig(**data.get("data_logging", {}))
    feedback = FeedbackConfig(**data.get("feedback", {}))
    return AppConfig(
        models=models,
        audio=audio,
        wake=wake,
        data_logging=data_logging,
        feedback=feedback,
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
