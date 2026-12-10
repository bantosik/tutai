"""A push-button dictation lands at the cursor; a spoken one stays on
the clipboard. Both keep the whole transcript — the button path has no
spoken trigger, so there is no prefix to strip."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import localai.pipeline as pipeline_mod
from localai.config import AppConfig
from localai.pipeline import Pipeline
from localai.registers import RegisterFile
from localai.skills import SkillRegistry

BUILTIN = Path(pipeline_mod.__file__).parent / "skills_builtin"
SAID = "Dyktuję to do pola tekstowego"


class _STT:
    def load(self) -> None: ...

    def is_loaded(self) -> bool:
        return True

    def transcribe(self, audio) -> str:
        return SAID


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline_mod, "get_server_url", lambda: "http://127.0.0.1:8765")
    monkeypatch.setattr(pipeline_mod, "_play_sound_async", lambda *a, **k: None)
    monkeypatch.setattr("localai.cli_dispatch._notify", lambda *a, **k: None)
    empty = tmp_path / "user"
    empty.mkdir()
    pipe = Pipeline(
        AppConfig(),
        skills=SkillRegistry(builtin_dir=BUILTIN, user_dir=empty,
                             legacy_user_dir=tmp_path / "legacy", watch=False),
        registers=RegisterFile(path=tmp_path / "registers.json", watch=False),
    )
    pipe.stt = _STT()  # type: ignore[assignment]

    copied: list[str] = []
    pasted: list[int] = []
    real_run = pipeline_mod.subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd == ["pbcopy"]:
            copied.append(k.get("input", ""))
            return None
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(pipeline_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(pipeline_mod, "_paste_clipboard", lambda: pasted.append(1))

    def _run(paste: bool):
        match = pipe.skill_match("dictation", paste=paste)
        assert match is not None
        pipe.process_command(np.zeros(16000, dtype=np.float32), match=match)
        return copied, pasted

    return _run


def test_button_dictation_pastes_and_keeps_clipboard(run) -> None:
    copied, pasted = run(paste=True)
    assert copied == [SAID]
    assert pasted == [1]


def test_without_paste_it_is_clipboard_only(run) -> None:
    copied, pasted = run(paste=False)
    assert copied == [SAID]
    assert pasted == []
