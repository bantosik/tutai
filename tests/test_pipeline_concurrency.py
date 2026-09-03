"""Spoken commands must not queue behind each other for no reason.

The bug this pins, from the event log: "Run Whatsapp" took 488ms of STT,
0ms of classification (a regex shortcut, no model call at all) and 185ms
of osascript — and waited **29.5 seconds** before its STT even started,
behind an explain-snippet it shared no resource with. A lock held across
the whole of process_command made every command wait for every other.

What genuinely needs serialising is much narrower: in-process models,
which are not thread-safe, and the register machine, which is the one
dispatch that touches shared mutable pipeline state.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pytest

from localai.config import AppConfig
from localai.pipeline import MAX_CONCURRENT_COMMANDS, Pipeline
from localai.registers import RegisterFile
from localai.skills import SkillRegistry

SLEEP = 0.3


class _SlowSTT:
    """Transcribes slowly and returns nothing, so process_command returns
    right after STT — the phase under test, with no dispatch to stub."""

    def __init__(self) -> None:
        self.concurrent = 0
        self.max_concurrent = 0
        self._lock = threading.Lock()

    def load(self) -> None: ...

    def is_loaded(self) -> bool:
        return True

    def transcribe(self, audio):
        with self._lock:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
        time.sleep(SLEEP)
        with self._lock:
            self.concurrent -= 1
        return ""


def _pipeline(tmp_path: Path, monkeypatch,
              server: str | None) -> tuple[Pipeline, _SlowSTT]:
    monkeypatch.setattr("localai.pipeline.get_server_url", lambda: server)
    empty = tmp_path / "skills"
    empty.mkdir(exist_ok=True)
    pipe = Pipeline(
        AppConfig(),
        skills=SkillRegistry(builtin_dir=empty, user_dir=empty,
                             legacy_user_dir=tmp_path / "legacy", watch=False),
        registers=RegisterFile(path=tmp_path / "registers.json", watch=False),
    )
    stt = _SlowSTT()
    pipe.stt = stt  # type: ignore[assignment]
    # Returned rather than read back off the pipeline: `pipe.stt` is typed
    # as the real backends, and reaching through it for a fake's counters
    # is how a test starts arguing with the type checker.
    return pipe, stt


def _run(pipe: Pipeline, n: int) -> float:
    audio = np.zeros(16000, dtype=np.float32)
    threads = [threading.Thread(target=pipe.process_command, args=(audio,))
               for _ in range(n)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return time.monotonic() - t0


@pytest.mark.slow
def test_commands_do_not_queue_behind_each_other_in_server_mode(tmp_path, monkeypatch):
    pipe, stt = _pipeline(tmp_path, monkeypatch, server="http://127.0.0.1:8765")
    elapsed = _run(pipe, 3)
    assert stt.max_concurrent > 1, "commands still serialised"
    # Serialised would be ~3x SLEEP; concurrent is ~1x.
    assert elapsed < SLEEP * 2, f"took {elapsed:.2f}s for 3 commands"


@pytest.mark.slow
def test_in_process_models_are_still_serialised(tmp_path, monkeypatch):
    # Whisper and llama-cpp are not thread-safe. The guard has to
    # discriminate, or narrowing the lock trades a queue for a crash.
    pipe, stt = _pipeline(tmp_path, monkeypatch, server=None)
    _run(pipe, 3)
    assert stt.max_concurrent == 1


@pytest.mark.slow
def test_concurrency_is_bounded(tmp_path, monkeypatch):
    # Unbounded would let a burst open more concurrent generations than
    # the inference server will schedule anyway.
    pipe, stt = _pipeline(tmp_path, monkeypatch, server="http://127.0.0.1:8765")
    _run(pipe, MAX_CONCURRENT_COMMANDS + 3)
    assert stt.max_concurrent <= MAX_CONCURRENT_COMMANDS


def test_the_model_guard_discriminates(tmp_path, monkeypatch):
    import contextlib
    remote, _ = _pipeline(tmp_path, monkeypatch, server="http://127.0.0.1:8765")
    local, _ = _pipeline(tmp_path, monkeypatch, server=None)
    assert isinstance(remote._model_guard(), contextlib.nullcontext)
    assert local._model_guard() is local._model_lock
