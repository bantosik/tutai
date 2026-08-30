"""Model provisioning must follow the config, not a hardcoded table.

The bug this replaces: `MODELS` hardcoded `en_US-amy-medium` and a 4.4 GB
Mistral GGUF, while the config asked for `pl_PL-gosia-medium` and
`llm_backend: remote`. `make download-models` therefore downloaded 4.4 GB
nobody used plus the wrong voice, and fetched none of the six things actually
required. Deriving the download from `config.models.tts_model` makes that
drift structurally impossible.
"""

from __future__ import annotations

import pytest

from localai.config import AppConfig
from localai.models import (
    configured_piper_voice,
    piper_urls,
    provision_models,
)


# ── URL derivation ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "voice,expected_tail",
    [
        ("pl_PL-gosia-medium", "pl/pl_PL/gosia/medium/pl_PL-gosia-medium.onnx"),
        ("en_US-amy-medium", "en/en_US/amy/medium/en_US-amy-medium.onnx"),
        ("de_DE-thorsten-high", "de/de_DE/thorsten/high/de_DE-thorsten-high.onnx"),
    ],
)
def test_piper_url_is_derived_from_the_voice_id(voice: str, expected_tail: str) -> None:
    onnx, cfg = piper_urls(voice)
    assert onnx.endswith(expected_tail)
    assert cfg == onnx + ".json"


@pytest.mark.parametrize(
    "bad",
    [
        "gosia",
        "pl_PL-gosia",
        "pl_PL-gosia-medium-extra",
        "",
        # Three parts, but neither a real locale nor a real quality — this
        # one slipped through a naive len(parts) == 3 check.
        "not-a-voice",
        "pl_PL-gosia-supreme",
        "PL-gosia-medium",
    ],
)
def test_unparseable_voice_ids_are_rejected(bad: str) -> None:
    """Better a clear error than a 404 halfway through a download."""
    with pytest.raises(ValueError):
        piper_urls(bad)


# ── voice id from config ─────────────────────────────────────────────────

def test_voice_is_read_from_the_configured_path() -> None:
    cfg = AppConfig()
    cfg.models.tts_model = "~/.local/share/localai/models/pl_PL-gosia-medium.onnx"
    assert configured_piper_voice(cfg) == "pl_PL-gosia-medium"


def test_no_voice_when_tts_is_unset() -> None:
    cfg = AppConfig()
    cfg.models.tts_model = ""
    assert configured_piper_voice(cfg) is None


# ── provisioning ─────────────────────────────────────────────────────────

def _cfg(tmp_path, voice: str = "pl_PL-gosia-medium") -> AppConfig:
    cfg = AppConfig()
    cfg.models.tts_model = str(tmp_path / f"{voice}.onnx")
    cfg.models.tts_config = str(tmp_path / f"{voice}.onnx.json")
    cfg.models.llm_backend = "remote"
    cfg.models.llm_remote_model = "Qwen2.5-32B-Instruct-4bit"
    cfg.models.llm_intent_fast_model = "gemma-4-e4b-it-4bit"
    return cfg


def test_downloads_the_configured_voice_to_the_configured_path(tmp_path, monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_download(url, dest, desc=""):
        calls.append((url, str(dest)))
        dest.write_text("stub")

    monkeypatch.setattr("localai.models.download_file", fake_download)
    cfg = _cfg(tmp_path)

    assert provision_models(cfg) == 0
    assert len(calls) == 2
    for url, dest in calls:
        # The URL follows the config, not a table.
        assert "pl_PL-gosia-medium" in url and "pl/pl_PL/gosia/medium" in url
        assert str(tmp_path) in dest


def test_existing_files_are_not_redownloaded(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    from pathlib import Path

    Path(cfg.models.tts_model).write_text("already here")
    Path(cfg.models.tts_config).write_text("{}")

    calls: list[str] = []
    monkeypatch.setattr(
        "localai.models.download_file",
        lambda url, dest, desc="": calls.append(url),
    )
    assert provision_models(cfg) == 0
    assert calls == []


def test_a_bad_voice_id_is_a_reported_failure_not_a_crash(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    cfg.models.tts_model = str(tmp_path / "not-a-voice.onnx")
    monkeypatch.setattr(
        "localai.models.download_file",
        lambda url, dest, desc="": pytest.fail("must not attempt a download"),
    )
    assert provision_models(cfg) == 1


def test_download_failure_is_counted_not_raised(tmp_path, monkeypatch) -> None:
    """One unreachable file must not abort the whole report."""

    def boom(url, dest, desc=""):
        raise OSError("network down")

    monkeypatch.setattr("localai.models.download_file", boom)
    assert provision_models(_cfg(tmp_path)) == 2


def test_no_llm_is_ever_downloaded(tmp_path, monkeypatch, capsys) -> None:
    """The local GGUF path is deprecated. Provisioning must never pull a
    multi-gigabyte LLM again — oMLX owns that, and it is only reported."""
    monkeypatch.setattr(
        "localai.models.download_file",
        lambda url, dest, desc="": dest.write_text("stub"),
    )
    provision_models(_cfg(tmp_path))
    out = capsys.readouterr().out
    assert ".gguf" not in out.lower()
    assert "mistral" not in out.lower()
    # …but the models oMLX must supply are named, so the report is complete.
    assert "Qwen2.5-32B-Instruct-4bit" in out
    assert "gemma-4-e4b-it-4bit" in out
    assert "localai-doctor" in out


# ── the shipped example config must be followable ────────────────────────

def _example_config():
    """config.example.yaml, loaded the way the quickstart tells users to."""
    import os
    from pathlib import Path

    from localai.config import load_config

    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    old = os.environ.get("LOCALAI_CONFIG")
    os.environ["LOCALAI_CONFIG"] = str(example)
    try:
        return load_config()
    finally:
        if old is None:
            os.environ.pop("LOCALAI_CONFIG", None)
        else:
            os.environ["LOCALAI_CONFIG"] = old


def test_example_config_parses() -> None:
    assert _example_config() is not None


def test_example_config_names_a_fetchable_voice() -> None:
    """`make models` derives the URL from this value, so a voice id it cannot
    parse would leave a new user with no TTS and no error until runtime."""
    cfg = _example_config()
    voice = configured_piper_voice(cfg)
    assert voice, "config.example.yaml must name a TTS voice"
    piper_urls(voice)  # raises if the id is not derivable


def test_example_config_does_not_ask_for_a_model_nothing_provides() -> None:
    """The trap this guards: the example shipped `llm_backend: local` with a
    Mistral GGUF path, while `make models` no longer downloads any LLM. A new
    user got `doctor` reporting a missing model and a `make models` that would
    never fetch it — a loop with no exit.

    So: on the remote path llm_model must be empty, and on the local path it
    must be set (and then it is the user's job to fetch it, as README says).
    """
    m = _example_config().models
    if m.llm_backend == "remote":
        assert not m.llm_model, (
            "llm_backend is 'remote' but llm_model is set — doctor would demand "
            "a GGUF that nothing downloads"
        )
        assert m.llm_remote_model, "the remote path needs llm_remote_model"
    else:
        assert m.llm_model, "the local path needs an explicit llm_model"
