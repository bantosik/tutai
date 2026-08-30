"""Shared test fakes.

Before this file existed, three test modules hand-rolled near-identical
`ExecContext` fakes and wake-listener stubs. They are hoisted here so a
signature change in `registers.ExecContext` or `WakeListener` breaks one
place instead of three.
"""

from __future__ import annotations

from typing import Any

from localai.registers import ExecContext


# ── register / composer execution fakes ──────────────────────────────────

def make_ctx(
    clipboard: str = "",
    llm_reply: str = "LLM-RESULT",
    skills: dict[str, str] | None = None,
) -> tuple[ExecContext, dict]:
    """ExecContext with recording fakes. Returns (ctx, sink) where sink
    captures clipboard writes, pastes, and LLM prompts.

    `sink["copied"]` and `sink["pasted"]` are kept separate so a test can
    assert on either; use `sink_writes(sink)` when a test only cares that
    the text left the machine by one route or the other.
    """
    sink: dict = {"copied": [], "pasted": [], "prompts": []}

    def _llm(prompt: str) -> str:
        sink["prompts"].append(prompt)
        return llm_reply

    ctx = ExecContext(
        clipboard_read=lambda: clipboard,
        clipboard_write=lambda t: sink["copied"].append(t),
        paste=lambda t: sink["pasted"].append(t),
        llm=_llm,
        skill_body=lambda name: (skills or {}).get(name),
    )
    return ctx, sink


def sink_writes(sink: dict) -> list[str]:
    """Every text the context emitted, by either route, in order recorded.

    Some tests predate the copied/pasted split and only assert that a value
    was emitted at all — this keeps them honest without forcing them to care
    which mechanism carried it.
    """
    return sink["copied"] + sink["pasted"]


# ── wake-listener fakes ──────────────────────────────────────────────────

class FakeStream:
    """Stands in for `sd.InputStream` — records start/stop without opening
    any real CoreAudio device."""

    def __init__(self) -> None:
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True


def make_listener(**overrides: Any):
    """A WakeListener wired to no-op callbacks.

    Imported lazily: `localai.wake_listener` pulls in sounddevice, so
    modules that don't need it shouldn't pay for the import.
    """
    from localai.config import AudioConfig
    from localai.wake_listener import WakeListener

    kwargs: dict[str, Any] = dict(
        audio_config=AudioConfig(),
        wake_word="hey_jarvis",
        wake_threshold=0.5,
        on_state_change=lambda state, inflight: None,
        on_command_audio=lambda audio, uid, match, snap: None,
    )
    kwargs.update(overrides)
    return WakeListener(**kwargs)
