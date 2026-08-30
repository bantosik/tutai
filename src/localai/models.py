"""Model download and path management."""

from __future__ import annotations

import re
import shutil
import urllib.request
from pathlib import Path

from localai.config import AppConfig

# Models reach this machine three different ways, and conflating them is what
# made `make download-models` misleading: it fetched 4.4 GB of a deprecated
# local LLM plus an English voice, while the config asked for oMLX and a
# Polish one. Each class is handled where it belongs.
#
#   AUTO      Whisper (mlx_whisper -> HF cache), openWakeWord (ships in the
#             package), Silero VAD (fetched to the models dir on first load).
#             Nothing to provision; localai-doctor warns if a cache is cold.
#   MANAGED   The Piper TTS voice. Fetched here, and derived from
#             `config.models.tts_model` so it cannot drift from the config.
#   EXTERNAL  The LLM, served by oMLX from its own store. Verified by
#             localai-doctor, never provisioned here — see docs and README.
#
# The local llama-cpp GGUF path is deprecated (`llm_backend: remote`), so no
# LLM is downloaded automatically any more. README documents the manual
# `curl` for anyone reviving the in-process backend.

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0"
PIPER_QUALITIES = frozenset({"x_low", "low", "medium", "high"})
_LOCALE_RE = re.compile(r"[a-z]{2,3}_[A-Z]{2}")


def piper_urls(voice: str) -> tuple[str, str]:
    """(weights, config) URLs for a Piper voice id like `pl_PL-gosia-medium`.

    rhasspy/piper-voices lays voices out as
    `<lang>/<locale>/<name>/<quality>/<locale>-<name>-<quality>.onnx`, all of
    which is recoverable from the id — so the download follows whatever the
    config asks for instead of a hardcoded table that drifts away from it.
    """
    parts = voice.split("-")
    # A three-part split is not enough on its own: "not-a-voice" also has
    # three parts and would silently produce .../not/not/a/voice/... So the
    # locale and quality are validated against what Piper actually publishes.
    if len(parts) != 3 or not _LOCALE_RE.fullmatch(parts[0]) or parts[2] not in PIPER_QUALITIES:
        raise ValueError(
            f"{voice!r} is not a Piper voice id (expected "
            f"<locale>-<name>-<quality> with a locale like pl_PL and a quality "
            f"in {sorted(PIPER_QUALITIES)}, e.g. pl_PL-gosia-medium)"
        )
    locale, name, quality = parts
    lang = locale.split("_")[0]
    stem = f"{PIPER_BASE}/{lang}/{locale}/{name}/{quality}/{voice}"
    return f"{stem}.onnx", f"{stem}.onnx.json"


def configured_piper_voice(config: AppConfig) -> str | None:
    """The voice id implied by `config.models.tts_model`, or None if unset."""
    tts_model = (config.models.tts_model or "").strip()
    if not tts_model:
        return None
    return Path(tts_model).name.removesuffix(".onnx")


def download_file(url: str, dest: Path, desc: str = "") -> None:
    """Download a file with progress reporting, atomically."""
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


def validate_model_paths(config: AppConfig) -> list[str]:
    """Check configured model paths exist. Returns list of missing paths.

    Paths are expanded before the check: config.yaml conventionally writes
    them as `~/.local/share/localai/models/...`, and every consumer expands
    at the point of use (llm.py:48, tts.py:34-36). Omitting expanduser here
    reported every model as missing — this function had no callers until
    localai-doctor, so the bug was never observed.
    """
    missing = []

    # Whisper model is downloaded automatically by faster-whisper — skip check

    def _absent(p: str) -> bool:
        return not Path(p).expanduser().exists()

    if config.models.llm_model and _absent(config.models.llm_model):
        missing.append(f"LLM model: {config.models.llm_model}")

    if config.models.tts_model and _absent(config.models.tts_model):
        missing.append(f"TTS model: {config.models.tts_model}")

    if config.models.tts_config and _absent(config.models.tts_config):
        missing.append(f"TTS config: {config.models.tts_config}")

    return missing


def provision_models(config: AppConfig) -> int:
    """Fetch what this repo owns (the Piper voice) and report on the rest.

    Returns the number of failures, so callers can exit non-zero.
    """
    failures = 0
    print("── managed by this repo ──────────────────────────────────────")

    voice = configured_piper_voice(config)
    if voice is None:
        print("  TTS: models.tts_model is unset — nothing to fetch")
    else:
        try:
            onnx_url, json_url = piper_urls(voice)
        except ValueError as exc:
            print(f"  ✗ TTS: {exc}")
            print("    Download the voice by hand and point models.tts_model at it.")
            failures += 1
        else:
            targets = [
                (Path(config.models.tts_model).expanduser(), onnx_url),
                (
                    Path(config.models.tts_config or f"{config.models.tts_model}.json")
                    .expanduser(),
                    json_url,
                ),
            ]
            for dest, url in targets:
                if dest.exists():
                    print(f"  ✓ {dest.name} already present")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    download_file(url, dest, dest.name)
                except Exception as exc:
                    print(f"  ✗ {dest.name}: {exc}")
                    failures += 1

    print()
    print("── fetched automatically on first use ────────────────────────")
    print(f"  Whisper STT   {config.models.whisper_model} (Hugging Face cache)")
    print("  Wake word     openWakeWord (ships inside the installed package)")
    print("  Silero VAD    downloaded to the models dir on first capture")

    print()
    print("── provided by oMLX, not by this repo ────────────────────────")
    if config.models.llm_backend == "remote":
        for label, name in (
            ("llm_remote_model", config.models.llm_remote_model),
            ("llm_intent_fast_model", config.models.llm_intent_fast_model),
        ):
            print(f"  {label:<22} {name or '(unset)'}")
        print("  oMLX serves these from its own store (~/.omlx/models).")
        print("  Run `localai-doctor` to verify they are present and reachable.")
    else:
        print(f"  llm_backend is {config.models.llm_backend!r} — oMLX not in use.")
        print("  The in-process GGUF path is deprecated; see README > Models.")

    print()
    print("Verify the whole picture with: localai-doctor")
    return failures
