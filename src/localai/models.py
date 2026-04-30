"""Model download and path management."""

from __future__ import annotations

import shutil
import urllib.request
from pathlib import Path

from localai.config import AppConfig, get_models_dir

# Default model URLs
MODELS = {
    "llm": {
        "name": "mistral-7b-instruct-v0.3.Q4_K_M.gguf",
        "url": "https://huggingface.co/TheBloke/Mistral-7B-Instruct-v0.2-GGUF/resolve/main/mistral-7b-instruct-v0.2.Q4_K_M.gguf",
        "size_mb": 4370,
    },
    "tts_en": {
        "name": "en_US-amy-medium.onnx",
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/medium/en_US-amy-medium.onnx",
        "size_mb": 63,
    },
    "tts_en_config": {
        "name": "en_US-amy-medium.onnx.json",
        "url": "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
        "size_mb": 1,
    },
}


def download_file(url: str, dest: Path, desc: str = "") -> None:
    """Download a file with progress reporting."""
    print(f"Downloading {desc or dest.name}...")

    def _progress(block_num: int, block_size: int, total_size: int) -> None:
        downloaded = block_num * block_size
        if total_size > 0:
            pct = min(100, downloaded * 100 // total_size)
            mb = downloaded / (1024 * 1024)
            total_mb = total_size / (1024 * 1024)
            print(f"\r  {mb:.0f}/{total_mb:.0f} MB ({pct}%)", end="", flush=True)

    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        urllib.request.urlretrieve(url, tmp, reporthook=_progress)
        print()  # newline after progress
        shutil.move(tmp, dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    print(f"  Saved to {dest}")


def download_default_models(config: AppConfig, components: list[str] | None = None) -> None:
    """Download default models to the configured models directory.

    Args:
        config: App configuration.
        components: List of components to download ('llm', 'tts'). None = all.
    """
    models_dir = get_models_dir(config)
    targets = components or ["llm", "tts"]

    for component in targets:
        if component == "llm":
            info = MODELS["llm"]
            dest = models_dir / info["name"]
            if dest.exists():
                print(f"LLM model already exists: {dest}")
            else:
                download_file(info["url"], dest, f"LLM ({info['size_mb']} MB)")

        elif component == "tts":
            for key in ("tts_en", "tts_en_config"):
                info = MODELS[key]
                dest = models_dir / info["name"]
                if dest.exists():
                    print(f"TTS file already exists: {dest}")
                else:
                    download_file(info["url"], dest, info["name"])

    # Print config paths for the user
    print("\nAdd these to your ~/.config/localai/config.yaml:")
    llm_path = models_dir / MODELS["llm"]["name"]
    tts_path = models_dir / MODELS["tts_en"]["name"]
    tts_config_path = models_dir / MODELS["tts_en_config"]["name"]
    print(f"""
models:
  llm_model: "{llm_path}"
  tts_model: "{tts_path}"
  tts_config: "{tts_config_path}"
""")


def validate_model_paths(config: AppConfig) -> list[str]:
    """Check configured model paths exist. Returns list of missing paths."""
    missing = []

    # Whisper model is downloaded automatically by faster-whisper — skip check

    if config.models.llm_model and not Path(config.models.llm_model).exists():
        missing.append(f"LLM model: {config.models.llm_model}")

    if config.models.tts_model and not Path(config.models.tts_model).exists():
        missing.append(f"TTS model: {config.models.tts_model}")

    if config.models.tts_config and not Path(config.models.tts_config).exists():
        missing.append(f"TTS config: {config.models.tts_config}")

    return missing
