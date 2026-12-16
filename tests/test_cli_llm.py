"""`tutai-llm` on the supported setup: oMLX serves the model, so there is no
GGUF path in the config and the command must not ask for one."""

from __future__ import annotations

import pytest

from tutai import cli_llm
from tutai.config import AppConfig, ModelConfig


class _FakeLLM:
    seen: list[ModelConfig] = []

    def __init__(self, models: ModelConfig) -> None:
        self.seen.append(models)

    def load(self) -> None: ...

    def generate(self, prompt: str, system: str, **_kw: object) -> str:
        return f"echo {prompt}"


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch):
    def _run(models: ModelConfig, *argv: str) -> int:
        _FakeLLM.seen = []
        monkeypatch.delenv("TUTAI_SERVER", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        monkeypatch.setattr("sys.argv", ["tutai-llm", *argv])
        monkeypatch.setattr(cli_llm, "load_config", lambda: AppConfig(models=models))
        monkeypatch.setattr(cli_llm, "LLMInference", _FakeLLM)
        return cli_llm.main()

    return _run


def test_remote_needs_no_gguf(run, capsys) -> None:
    assert run(ModelConfig(llm_backend="remote", llm_model=""), "hi") == 0
    assert capsys.readouterr().out.strip() == "echo hi"


def test_model_flag_names_the_omlx_model(run) -> None:
    assert run(ModelConfig(llm_backend="remote", llm_model=""), "hi", "--model", "m") == 0
    assert _FakeLLM.seen[0].llm_remote_model == "m"


def test_local_without_a_model_still_fails(run) -> None:
    assert run(ModelConfig(llm_backend="local", llm_model=""), "hi") == 1
