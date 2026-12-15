"""Memory profiles: `profile: small | large` in config.yaml.

The guarantees that matter: a config with no profile behaves exactly as it
did before profiles existed (an existing install changes nothing until it
opts in), a profile only fills defaults so every explicit value still wins,
the shipped example is the small one, and the server warms only what the
profile's `server.preload` names.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from localai import doctor, server
from localai.config import PROFILES, AppConfig, _dict_to_config, load_config

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.yaml"


def test_no_profile_changes_nothing() -> None:
    assert _dict_to_config({}) == AppConfig()


def test_small_profile_holds_one_llm_and_no_embedder() -> None:
    cfg = _dict_to_config({"profile": "small"})
    assert cfg.profile == "small"
    assert cfg.models.llm_backend == "remote"
    assert cfg.models.llm_remote_model == cfg.models.llm_intent_fast_model
    assert "32B" not in cfg.models.llm_remote_model
    assert cfg.models.app_select_embedder == ""
    assert cfg.server.preload == ["whisper"]


def test_large_profile_is_the_big_machine() -> None:
    cfg = _dict_to_config({"profile": "large"})
    assert cfg.models.llm_remote_model == "Qwen2.5-32B-Instruct-4bit"
    assert cfg.models.app_select_embedder == "BAAI/bge-m3"
    assert set(cfg.server.preload) == {"whisper", "app_selector"}


def test_explicit_values_win_over_the_profile() -> None:
    cfg = _dict_to_config({
        "profile": "small",
        "models": {"llm_remote_model": "Qwen3-8B-4bit"},
        "server": {"preload": []},
    })
    assert cfg.models.llm_remote_model == "Qwen3-8B-4bit"
    # Untouched keys still come from the profile.
    assert cfg.models.llm_intent_fast_model == "gemma-4-e4b-it-4bit"
    assert cfg.server.preload == []


def test_profile_presets_are_not_mutated_by_loading() -> None:
    before = yaml.safe_dump(PROFILES)
    _dict_to_config({"profile": "small", "models": {"llm_remote_model": "x"}})
    assert yaml.safe_dump(PROFILES) == before


def test_unknown_profile_is_an_error_not_a_silent_default() -> None:
    with pytest.raises(ValueError, match="unknown profile"):
        _dict_to_config({"profile": "medium"})


def test_shipped_example_is_the_small_profile(monkeypatch) -> None:
    monkeypatch.setenv("LOCALAI_CONFIG", str(EXAMPLE))
    cfg = load_config()
    assert cfg.profile == "small"
    assert cfg.models.llm_remote_model == "gemma-4-e4b-it-4bit"
    assert cfg.models.app_select_embedder == ""


# ── doctor ───────────────────────────────────────────────────────────────

def test_doctor_warns_when_the_profile_outgrows_the_machine() -> None:
    r = doctor.check_memory_profile("large", 16.0)
    assert r.status == doctor.WARN and "profile: small" in r.fix


def test_doctor_ok_when_it_fits() -> None:
    assert doctor.check_memory_profile("small", 16.0).status == doctor.OK
    assert doctor.check_memory_profile("", 8.0).status == doctor.OK


def test_doctor_warns_when_memory_is_unreadable() -> None:
    assert doctor.check_memory_profile("small", None).status == doctor.WARN


# ── server preload ───────────────────────────────────────────────────────

class _Recorder:
    def __init__(self, config) -> None:
        self.config = config
        self.calls: list[str] = []
        recorder = self

        class _Sel:
            def warm(self, _apps) -> None:
                recorder.calls.append("app_selector")

        self._sel = _Sel()

    def get_stt(self, *a, **k):
        self.calls.append("whisper")

    @property
    def app_selector(self):
        return self._sel

    def status(self) -> dict:
        return {"whisper": [], "llm": False, "tts": False}


@pytest.mark.parametrize(
    ("preload", "expected"),
    [([], set()), (["whisper"], {"whisper"}), (["whisper", "app_selector"],
                                                {"whisper", "app_selector"})],
)
def test_lifespan_warms_only_what_preload_names(monkeypatch, tmp_path, preload, expected) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"server": {"preload": preload}}))
    monkeypatch.setenv("LOCALAI_CONFIG", str(p))
    made: list[_Recorder] = []

    def fake_models(config):
        made.append(_Recorder(config))
        return made[-1]

    monkeypatch.setattr(server, "_Models", fake_models)
    monkeypatch.setattr(server, "installed_apps", lambda: {})
    # Run the warm-ups inline so the assertion does not race them.
    monkeypatch.setattr(server._inference_executor, "submit", lambda fn: fn())

    monkeypatch.setattr(server, "_start_background", lambda target, name: target())
    monkeypatch.setattr(server._inference_executor, "shutdown", lambda wait=False: None)
    with TestClient(server.app):
        pass
    assert set(made[0].calls) == expected
