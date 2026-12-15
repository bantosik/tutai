"""Push-button capture: binding parsing, the press/release decision, and
the wake listener's start/stop-on-button behaviour.

The event tap itself needs a window server and the Accessibility grant,
so it is not exercised here; everything it delegates to is."""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest
import sounddevice as sd

from localai import buttons, wake_listener
from localai.buttons import Binding, ButtonMap, parse_binding
from localai.wake_listener import S_ARMED, S_LISTENING, S_PAUSED, S_STOPPED, CaptureProfile, TriggerMatch
from tests.helpers import FakeStream, make_listener

# ── parse_binding ────────────────────────────────────────────────────────


def test_parse_mouse_and_key() -> None:
    assert parse_binding("mouse:4") == Binding("mouse", 4)
    assert parse_binding(" Key:F18 ") == Binding("key", 79)
    assert parse_binding("") is None


@pytest.mark.parametrize("spec", ["mouse:0", "mouse:1", "mouse:x", "key:a", "wheel:1"])
def test_parse_refuses(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_binding(spec)


def test_two_actions_on_one_button_refused() -> None:
    with pytest.raises(ValueError):
        ButtonMap({"dictation": Binding("mouse", 3), "command": Binding("mouse", 3)})


# ── ButtonMap.classify ───────────────────────────────────────────────────

_MAP = ButtonMap({"dictation": Binding("mouse", 4), "command": Binding("key", 79)})


def test_press_fires_release_only_swallowed() -> None:
    assert _MAP.classify(buttons._OTHER_MOUSE_DOWN, 4) == ("dictation", True)
    assert _MAP.classify(buttons._OTHER_MOUSE_UP, 4) == (None, True)
    assert _MAP.classify(buttons._KEY_DOWN, 79) == ("command", True)


def test_unbound_events_pass_through() -> None:
    assert _MAP.classify(buttons._OTHER_MOUSE_DOWN, 3) == (None, False)
    assert _MAP.classify(buttons._KEY_DOWN, 4) == (None, False)  # keycode 4 ≠ mouse 4


def test_key_autorepeat_does_not_refire() -> None:
    """Holding an F-key must not toggle the capture on and off."""
    assert _MAP.classify(buttons._KEY_DOWN, 79, autorepeat=True) == (None, True)


# ── WakeListener.request_capture ─────────────────────────────────────────

_DICTATION = TriggerMatch(
    profile=CaptureProfile(silence_s=4.0, max_s=180.0),
    payload={"skill_name": "dictation"},
)


def _chunk() -> np.ndarray:
    # Quiet, but not digital silence: that is a mic which is not live yet.
    return np.full((wake_listener.OWW_FRAME, 1), 1e-4, dtype=np.float32)


@pytest.fixture
def listener(monkeypatch):
    dispatched: list = []
    done = threading.Event()

    def on_audio(audio, uid, match, snap):
        dispatched.append((audio, match))
        done.set()

    lst = make_listener(on_command_audio=on_audio)
    monkeypatch.setattr(lst, "_play_beep", lambda tone: None)
    monkeypatch.setattr(lst._vad, "predict", lambda sub: 0.0)
    lst._state = S_LISTENING
    lst.dispatched = dispatched  # type: ignore[attr-defined]
    lst.done = done  # type: ignore[attr-defined]
    return lst


def test_dictation_button_arms_with_long_profile(listener) -> None:
    assert listener.request_capture(_DICTATION) is True
    listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)
    assert listener.state == S_ARMED
    assert listener._current_profile.max_s == 180.0
    # The button decided; prefix detection must not run and override it.
    assert listener._prefix_fired is True


def test_command_button_arms_with_default_profile(listener) -> None:
    listener.request_capture(None)
    listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)
    assert listener.state == S_ARMED
    assert listener._current_profile == listener._default_profile
    assert listener._prefix_fired is False


def test_second_press_stops_and_dispatches_preset(listener) -> None:
    listener.request_capture(_DICTATION)
    listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)
    listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)
    listener.request_capture(None)
    listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)
    assert listener.state == S_LISTENING
    assert listener.done.wait(2.0)
    audio, match = listener.dispatched[0]
    assert match is _DICTATION
    assert len(audio) == 3 * wake_listener.OWW_FRAME


def _tick(listener, n: int = 1) -> None:
    for _ in range(n):
        listener._audio_callback(_chunk(), wake_listener.OWW_FRAME, None, None)


def test_released_only_for_bound_up_events() -> None:
    assert _MAP.released(buttons._KEY_UP, 79) is True
    assert _MAP.released(buttons._OTHER_MOUSE_UP, 4) is True
    assert _MAP.released(buttons._KEY_DOWN, 79) is False
    assert _MAP.released(buttons._KEY_UP, 80) is False


def test_silence_does_not_finalize_while_held(listener) -> None:
    """Push-to-talk: a thinking pause must not cut the capture."""
    profile = CaptureProfile(silence_s=0.0, max_s=180.0)
    listener.request_capture(TriggerMatch(profile=profile, payload={}))
    listener.set_button_held(True)
    _tick(listener)
    listener._heard_voice = True
    _tick(listener, 5)
    assert listener.state == S_ARMED
    listener.set_button_held(False)
    _tick(listener, 2)  # first starts the silence clock, second trips it
    assert listener.state == S_LISTENING


def test_release_finishes_capture(listener) -> None:
    listener.request_capture(_DICTATION)
    _tick(listener, 2)
    listener.finish_capture()
    _tick(listener)
    assert listener.state == S_LISTENING
    assert listener.done.wait(2.0)
    assert listener.dispatched[0][1] is _DICTATION


def test_release_never_starts_a_capture(listener) -> None:
    listener.finish_capture()
    _tick(listener)
    assert listener.state == S_LISTENING
    assert listener.dispatched == []


def test_stopped_listener_refuses(listener) -> None:
    listener._state = S_STOPPED
    assert listener.request_capture(None) is False
    assert listener._capture_request is None


# ── buttons while the wake word is paused ────────────────────────────────


def _wait(condition) -> None:
    deadline = time.monotonic() + 2.0
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


@pytest.fixture
def paused(listener, monkeypatch):
    listener.streams = []

    def new_stream():
        listener.streams.append(FakeStream())
        return listener.streams[-1]

    monkeypatch.setattr(listener, "_new_stream", new_stream)
    listener._stream = FakeStream()
    listener.pause()
    assert listener.state == S_PAUSED and listener._stream is None
    return listener


def test_button_while_paused_captures_then_closes_the_mic(paused) -> None:
    assert paused.request_capture(_DICTATION) is True
    _wait(lambda: paused._stream is not None)
    _tick(paused, 2)
    assert paused.state == S_ARMED
    assert paused.is_paused, "the wake word is still off during the capture"
    paused.finish_capture()
    _tick(paused)
    assert paused.state == S_PAUSED
    assert paused.done.wait(2.0)
    assert paused.dispatched[0][1] is _DICTATION
    _wait(lambda: paused._stream is None)
    assert paused.streams[0].closed


def _dead_tick(listener) -> None:
    zeros = np.zeros((wake_listener.OWW_FRAME, 1), dtype=np.float32)
    listener._audio_callback(zeros, wake_listener.OWW_FRAME, None, None)


def test_capture_starts_once_the_opened_mic_is_live(paused) -> None:
    paused.request_capture(_DICTATION)
    _wait(lambda: paused._stream is not None)
    _dead_tick(paused)
    assert paused.state == S_PAUSED, "no start sound while the headset sends zeros"
    _tick(paused)
    assert paused.state == S_ARMED


def test_mic_that_stays_silent_starts_after_the_timeout(paused, monkeypatch) -> None:
    monkeypatch.setattr(wake_listener, "_MIC_LIVE_TIMEOUT_S", 0.0)
    paused.request_capture(_DICTATION)
    _wait(lambda: paused._stream is not None)
    _dead_tick(paused)
    assert paused.state == S_ARMED


def test_release_before_the_mic_is_live_captures_nothing(paused) -> None:
    paused.request_capture(_DICTATION)
    _wait(lambda: paused._stream is not None)
    paused.finish_capture()
    _dead_tick(paused)
    assert paused.state == S_PAUSED and paused._capture_request is None
    _wait(lambda: paused._stream is None)
    assert paused.dispatched == []


def test_cancel_while_paused_returns_to_paused(paused) -> None:
    paused.request_capture(None)
    _wait(lambda: paused._stream is not None)
    _tick(paused)
    paused.cancel()
    _tick(paused)
    assert paused.state == S_PAUSED
    _wait(lambda: paused._stream is None)
    assert paused.dispatched == []


def test_press_before_the_mic_closed_keeps_it(paused) -> None:
    """The closing thread must not take the mic from a new capture."""
    paused._stream = FakeStream()
    paused._capture_request = (_DICTATION,)
    paused._close_if_paused()
    assert paused._stream is not None


def test_resume_during_a_button_capture_ends_listening(paused) -> None:
    paused.request_capture(_DICTATION)
    _wait(lambda: paused._stream is not None)
    _tick(paused)
    assert paused.resume() is True
    assert paused.state == S_ARMED and not paused.is_paused
    paused.finish_capture()
    _tick(paused)
    assert paused.state == S_LISTENING
    assert paused._stream is not None


def test_mic_that_will_not_open_is_reported(paused, monkeypatch) -> None:
    errors: list[int] = []
    paused._on_mic_error = lambda: errors.append(1)

    def fail():
        raise sd.PortAudioError("Error opening InputStream", -9986)

    monkeypatch.setattr(paused, "_open_stream", fail)
    paused.request_capture(_DICTATION)
    _wait(lambda: errors)
    assert paused.state == S_PAUSED
    assert paused._capture_request is None
