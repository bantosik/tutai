"""Guard pause → resume recovery on the wake listener's mic stream.

The bug this locks down: `resume()` called `_open_stream()` bare. When
PortAudio's cached CoreAudio device list had gone stale — a Bluetooth
headset flipping HFP↔A2DP as a side effect of the pause itself is the
usual cause — the reopen raised PortAudioError(-9986) straight out of the
rumps menu callback. The listener stayed PAUSED, the menu kept saying
"Resume Listening", nothing told the user anything, and every subsequent
click threw the same traceback. Only a restart of the agent recovered it.

Two guarantees are tested here:
  1. `_open_stream` re-initialises PortAudio and retries once, so the
     common stale-device case heals itself.
  2. If the retry also fails, `resume()` reports False and leaves the
     listener PAUSED — never a state that claims "listening" over a dead
     stream, and never an exception escaping into the menu callback.
"""

from __future__ import annotations

from types import SimpleNamespace

import sounddevice as sd

from localai import wake_listener
from localai.wake_listener import S_LISTENING, S_PAUSED, WakeListener
from tests.helpers import FakeStream, make_listener


def _paused(listener: WakeListener, stream: object) -> None:
    """Put the listener in PAUSED without touching real audio hardware."""
    listener._stream = stream          # type: ignore[assignment]
    listener._state = S_PAUSED


def test_transient_failure_recovers_with_a_short_wait(monkeypatch) -> None:
    """First failure is assumed to be the AudioUnit release window: sleep
    and retry, without the heavier PortAudio re-enumeration."""
    listener = make_listener()
    _paused(listener, None)

    attempts: list[int] = []
    reinits: list[int] = []
    sleeps: list[float] = []
    good = FakeStream()

    def fake_new_stream():
        attempts.append(1)
        if len(attempts) == 1:
            raise sd.PortAudioError("Internal PortAudio error", -9986)
        return good

    monkeypatch.setattr(listener, "_new_stream", fake_new_stream)
    monkeypatch.setattr(WakeListener, "_reinit_portaudio", staticmethod(lambda: reinits.append(1)))
    monkeypatch.setattr(wake_listener.time, "sleep", sleeps.append)

    assert listener.resume() is True
    assert listener.state == S_LISTENING
    assert len(attempts) == 2
    assert sleeps, "first retry should wait for the AudioUnit to release"
    assert not reinits, "must not re-enumerate PortAudio for a transient failure"
    assert listener._stream is good


def test_persistent_failure_escalates_to_portaudio_reinit(monkeypatch) -> None:
    """A stale CoreAudio device list does not heal by waiting — only
    re-enumerating fixes it, so the second retry escalates.

    This is the case the reported bug actually was: three menu clicks
    minutes apart, all failing identically. A transient window would have
    cleared in between.
    """
    listener = make_listener()
    _paused(listener, None)

    order: list[str] = []
    good = FakeStream()

    def fake_new_stream():
        order.append("open")
        if order.count("open") < 3:
            raise sd.PortAudioError("Internal PortAudio error", -9986)
        return good

    monkeypatch.setattr(listener, "_new_stream", fake_new_stream)
    monkeypatch.setattr(
        WakeListener, "_reinit_portaudio", staticmethod(lambda: order.append("reinit"))
    )
    monkeypatch.setattr(wake_listener.time, "sleep", lambda s: order.append("sleep"))

    assert listener.resume() is True
    # Cheap remedy first, re-enumeration only after it fails.
    assert order == ["open", "sleep", "open", "reinit", "open"]
    assert listener._stream is good


def test_resume_stays_paused_when_device_is_really_gone(monkeypatch) -> None:
    """Both attempts fail (mic genuinely unavailable): report, don't wedge."""
    listener = make_listener()
    _paused(listener, None)

    states: list[str] = []
    listener._on_state_change = lambda state, inflight: states.append(state)

    def always_fails():
        raise sd.PortAudioError("Error opening InputStream", -9986)

    monkeypatch.setattr(listener, "_new_stream", always_fails)
    monkeypatch.setattr(WakeListener, "_reinit_portaudio", staticmethod(lambda: None))
    monkeypatch.setattr(wake_listener.time, "sleep", lambda s: None)

    assert listener.resume() is False, "caller needs to know it failed"
    assert listener.state == S_PAUSED, "must not claim to be listening"
    assert listener._stream is None, "no half-open stream left behind"
    assert states == [S_PAUSED], "UI is repainted as paused after the failed click"


def test_resume_leaves_no_stale_stream_when_start_fails(monkeypatch) -> None:
    """A stream that constructs but fails on start() must not be retained —
    otherwise `_open_stream`'s `if self._stream is not None: return` guard
    makes every later resume a silent no-op over a dead stream."""
    listener = make_listener()
    _paused(listener, None)

    class _StartFails(FakeStream):
        def start(self) -> None:
            raise sd.PortAudioError("Error starting InputStream", -9986)

    monkeypatch.setattr(listener, "_new_stream", lambda: _StartFails())
    monkeypatch.setattr(WakeListener, "_reinit_portaudio", staticmethod(lambda: None))
    monkeypatch.setattr(wake_listener.time, "sleep", lambda s: None)

    assert listener.resume() is False
    assert listener._stream is None


def test_pause_resume_roundtrip_uses_a_fresh_stream(monkeypatch) -> None:
    """pause() must drop the old stream object; resume() must build a new
    one rather than restarting the closed handle."""
    listener = make_listener()
    first, second = FakeStream(), FakeStream()
    built = [first, second]
    monkeypatch.setattr(listener, "_new_stream", lambda: built.pop(0))
    monkeypatch.setattr(WakeListener, "_reinit_portaudio", staticmethod(lambda: None))

    listener._state = S_LISTENING
    listener._open_stream()
    assert listener._stream is first

    listener.pause()
    assert listener.state == S_PAUSED
    assert listener._stream is None

    assert listener.resume() is True
    assert listener._stream is second
    assert second.started


def test_toggle_pause_notifies_the_user_when_resume_fails(monkeypatch) -> None:
    """The menu callback must tell the user when the mic can't be reopened.

    Without this, a failed resume is invisible: the menu still reads
    "Resume Listening", the listener is still PAUSED, and the only trace is
    a traceback in a log file nobody is tailing. That is exactly how the
    original bug presented as "the app does not respond".

    `_toggle_pause` only touches `self._wake_listener`, so it is exercised
    unbound against a stub rather than constructing a real LocalAIApp (which
    would build the whole rumps menu and a Pipeline).
    """
    from localai import cli_dispatch
    from localai.app import LocalAIApp

    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        cli_dispatch, "_notify", lambda title, msg: notes.append((title, msg))
    )

    class _StubListener:
        is_paused = True

        def __init__(self) -> None:
            self.resumed = 0

        def resume(self) -> bool:
            self.resumed += 1
            return False

        def pause(self) -> None:
            raise AssertionError("pause() must not be called while paused")

    stub_listener = _StubListener()
    app = SimpleNamespace(_wake_listener=stub_listener)

    # Unbound call with a stub self: exercising the method's logic without
    # building a real rumps App (menus, Pipeline, models).
    LocalAIApp._toggle_pause(app, None)  # pyright: ignore[reportArgumentType]

    assert stub_listener.resumed == 1
    assert len(notes) == 1, "a failed resume must surface to the user"
    title, msg = notes[0]
    assert "microphone" in msg.lower(), f"notification should name the cause: {msg!r}"


def test_toggle_pause_is_silent_when_resume_succeeds(monkeypatch) -> None:
    """The happy path must not nag."""
    from localai import cli_dispatch
    from localai.app import LocalAIApp

    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        cli_dispatch, "_notify", lambda title, msg: notes.append((title, msg))
    )

    app = SimpleNamespace(
        _wake_listener=SimpleNamespace(is_paused=True, resume=lambda: True)
    )
    # Unbound call with a stub self: exercising the method's logic without
    # building a real rumps App (menus, Pipeline, models).
    LocalAIApp._toggle_pause(app, None)  # pyright: ignore[reportArgumentType]
    assert notes == []
