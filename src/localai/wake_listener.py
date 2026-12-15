"""Always-on wake-word listener.

A persistent mic stream feeds audio frames to openWakeWord at 80ms cadence.
When the configured wake word fires, the listener captures the next utterance
(terminated by Silero VAD silence or a hard timeout) and hands the audio to
`on_command_audio` for downstream STT + dispatch.

State machine:
    LISTENING ──wake-word fires──▶ ARMED ──silence/timeout──▶ PROCESSING
        ▲                            │                            │
        │                            └──cancel──┐                 │
        └──────────────────────────────────────────────worker done┘
    PAUSED ──resume──▶ LISTENING (closes stream so the mic indicator clears)
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import sounddevice as sd

from localai.config import AudioConfig
from localai.datalog import DataLoggerProtocol, NullLogger


@dataclass(frozen=True)
class CaptureProfile:
    """How long to keep recording after voice ends, and the hard cap.

    `silence_s` — seconds of continuous silence (post-voice) that finalize
    the capture. Tight (~0.7) for short commands, lenient (~3-4) for
    dictation/notes where mid-utterance pauses are normal.
    `max_s` — hard cap regardless of VAD. Tight (~8) for commands, very
    long (~180) for dictation.
    """
    silence_s: float
    max_s: float


@dataclass(frozen=True)
class TriggerMatch:
    """Result of trigger detection on the prefix of an utterance.

    `profile` is applied immediately to the in-progress capture (mid-flight
    profile switch). `payload` is opaque to WakeListener — it threads it
    through to the dispatch callback so the consumer (Pipeline) knows what
    to do post-finalize.
    """
    profile: CaptureProfile
    payload: Any = None

logger = logging.getLogger(__name__)


SAMPLE_RATE = 16000
OWW_FRAME = 1280  # 80ms at 16kHz — the native frame size openWakeWord expects.
SILERO_FRAME = 512

# Ignore wake-word fires for this long after returning to LISTENING. Even
# with model.reset() the mel-spectrogram window can briefly contain residual
# energy from the captured utterance or the done-beep — without a cooldown
# the listener self-retriggers in a tight loop.
_WAKE_COOLDOWN_S = 0.6

# Reopening the mic stream after a pause can fail two different ways; see
# _open_stream for the escalation ladder. Three attempts covers a transient
# AudioUnit release (attempt 2, after a short sleep) and a stale PortAudio
# device list (attempt 3, after re-enumerating), while keeping the worst case
# on the menu thread well under a second.
_OPEN_STREAM_RETRIES = 3
_OPEN_STREAM_RETRY_DELAY_S = 0.2

# A Bluetooth headset delivers exact digital zeros for a while after its mic
# opens (0.5-1.6s measured on a Logitech Zone Vibe 100). A capture that opens
# the mic waits for real samples, so the start sound means "speak now". Past
# this long it starts anyway: the mic may simply be muted in hardware.
_MIC_LIVE_TIMEOUT_S = 3.0

# Run command-capture VAD with a more permissive threshold than the wake
# detector — soft speech / mid-sentence pauses dip below 0.5, which would
# otherwise truncate the utterance early.
_COMMAND_VAD_THRESHOLD = 0.3

# Energy-based fallback for command capture. Silero VAD is sometimes
# silent on real speech (mic characteristics, compression on AirPods, etc.)
# — when that happens we still don't want to wait the full max_command_s.
# A frame is treated as voiced if EITHER Silero says so OR RMS is loud
# enough to be plausibly human speech. Quiet rooms idle around 0.001 RMS;
# normal speech is 0.02–0.1.
_COMMAND_RMS_FLOOR = 0.01


def _log(msg: str) -> None:
    print(f"[wake] {msg}", file=sys.stderr, flush=True)

S_STOPPED = "stopped"
S_LISTENING = "listening"
S_ARMED = "armed"
S_PAUSED = "paused"

# Note: there is no S_PROCESSING any more — once an utterance is captured
# the listener returns to S_LISTENING immediately so a fresh wake word can
# fire while the previous command is still being transcribed/dispatched.
# In-flight worker count is exposed via the on_state_change callback.


def _generate_beep(freq: float = 880.0, duration: float = 0.08) -> np.ndarray:
    """Short sine tone with 5ms fades — used as the wake-word audio cue."""
    n = int(SAMPLE_RATE * duration)
    t = np.linspace(0.0, duration, n, endpoint=False, dtype=np.float32)
    tone = (0.25 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    fade_n = max(1, int(SAMPLE_RATE * 0.005))
    ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
    tone[:fade_n] *= ramp
    tone[-fade_n:] *= ramp[::-1]
    return tone


# Two distinct tones so the user can tell wake (start of capture) from
# acknowledgment (end of capture, queued for processing) by ear alone.
_BEEP_WAKE = _generate_beep(freq=880.0, duration=0.08)
_BEEP_DONE = _generate_beep(freq=1320.0, duration=0.06)


class _SileroVAD:
    """Tiny ONNX-runtime wrapper for Silero VAD — used to detect end-of-speech
    during command capture. Mirrors the dual-signature handling in audio.py."""

    def __init__(self) -> None:
        self._session = None
        self._uses_state = False
        self._state = None
        self._h = None
        self._c = None

    def load(self) -> None:
        import onnxruntime as ort

        cache_dir = Path("~/.local/share/localai/models").expanduser()
        cache_dir.mkdir(parents=True, exist_ok=True)
        model_path = cache_dir / "silero_vad.onnx"
        if not model_path.exists():
            import urllib.request

            url = "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
            urllib.request.urlretrieve(url, model_path)
        self._session = ort.InferenceSession(
            str(model_path), providers=["CPUExecutionProvider"]
        )
        names = {i.name for i in self._session.get_inputs()}
        self._uses_state = "state" in names
        self.reset()

    def reset(self) -> None:
        if self._uses_state:
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
        else:
            self._h = np.zeros((2, 1, 64), dtype=np.float32)
            self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def predict(self, sub: np.ndarray) -> float:
        if self._session is None or len(sub) != SILERO_FRAME:
            return 1.0
        sr = np.array(SAMPLE_RATE, dtype=np.int64)
        audio = sub.reshape(1, -1).astype(np.float32)
        if self._uses_state:
            out, self._state = self._session.run(
                None, {"input": audio, "state": self._state, "sr": sr}
            )
        else:
            out, self._h, self._c = self._session.run(
                None, {"input": audio, "h": self._h, "c": self._c, "sr": sr}
            )
        return float(out[0][0])


class WakeListener:
    """Always-on wake-word listener that emits state changes and command audio.

    Threading: the audio callback runs on sounddevice's RT thread; per-frame
    work is bounded (one OWW + at most one VAD inference). Heavy downstream
    work (STT/LLM/dispatch) runs in a worker thread driven by `on_command_audio`.
    """

    def __init__(
        self,
        audio_config: AudioConfig,
        wake_word: str,
        wake_threshold: float,
        on_state_change: Callable[[str, int], None],
        on_command_audio: Callable[[np.ndarray, int, "TriggerMatch | None", dict | None], None],
        command_silence_s: float = 0.7,
        max_command_s: float = 8.0,
        data_logger: DataLoggerProtocol | None = None,
        prefix_stt: Callable[[np.ndarray], str] | None = None,
        match_trigger: Callable[[str], "TriggerMatch | None"] | None = None,
        prefix_trigger_s: float = 2.0,
        snapshot_factory: Callable[[], Any] | None = None,
        on_mic_error: Callable[[], None] | None = None,
    ) -> None:
        self._audio_config = audio_config
        self._wake_word = wake_word
        self._wake_threshold = wake_threshold
        self._on_state_change = on_state_change
        self._on_command_audio = on_command_audio
        self._on_mic_error = on_mic_error
        # Default capture profile (used until/unless trigger detection swaps
        # it mid-flight). Lenient default leaves a window for prefix-STT to
        # finish before the silence detector finalizes the utterance.
        self._default_profile = CaptureProfile(
            silence_s=command_silence_s, max_s=max_command_s
        )
        self._current_profile = self._default_profile
        self._datalog = data_logger or NullLogger()

        # Trigger detection — runs once per ARMED session, after ~prefix_trigger_s
        # of audio has accumulated. Both callbacks are optional; if either is
        # None the listener never tries trigger matching and behaves like
        # before this refactor.
        self._prefix_stt = prefix_stt
        self._match_trigger = match_trigger
        # Context snapshot at wake — freezes clipboard/selection the
        # moment the wake word fires, so copying the next snippet during
        # STT/classify of the previous command can't contaminate it
        # (see selection.py). Optional; None = dispatch-time live reads.
        self._snapshot_factory = snapshot_factory
        self._snapshot: Any | None = None
        self._prefix_trigger_s = prefix_trigger_s
        self._prefix_trigger_samples = int(prefix_trigger_s * SAMPLE_RATE)
        # State for the in-progress trigger check
        self._command_samples = 0
        self._prefix_fired = False
        self._matched: TriggerMatch | None = None
        # Each utterance gets a uid via datalog.next_uid() — that path
        # persists the counter to disk, so a menu-app restart picks up
        # where it left off and doesn't overwrite previous cmd_<uid>.wav
        # files.
        self._current_uid: int = -1
        self._current_wake_score: float = 0.0

        self._oww = None
        self._vad = _SileroVAD()
        self._stream: sd.InputStream | None = None
        self._lock = threading.RLock()
        self._state = S_STOPPED
        # Guards opening and closing the mic. Taken before _lock, never while
        # holding it: closing waits for the audio callback to return, and the
        # callback takes _lock.
        self._stream_lock = threading.RLock()
        # Where a capture returns to: PAUSED when a button started it while
        # the wake word was off, LISTENING otherwise.
        self._rest_state = S_LISTENING
        # In-flight workers: each captured utterance spawns one. Exposed to
        # the UI so it can show a "N processing" hint while still listening.
        self._inflight = 0
        self._command_chunks: list[np.ndarray] = []
        self._silence_started_at: float | None = None
        self._armed_started_at: float | None = None
        self._heard_voice = False
        self._cancel_armed = False
        # A button press (buttons.py) asking to start or stop a capture
        # without the wake word. Set from the event-tap thread, consumed
        # by the audio callback — same single-owner rule as _cancel_armed.
        # Holds a 1-tuple so "start with no preset match" (None inside)
        # is distinguishable from "nothing requested" (None outside).
        self._capture_request: tuple[TriggerMatch | None] | None = None
        # Push-to-talk: while the button is down, silence does not finalize.
        # Letting go sets _finish_request, consumed like _capture_request.
        self._button_held = False
        self._finish_request = False
        self._mic_wait_until = 0.0
        # monotonic-time stamp; wake-word fires before this are dropped.
        self._wake_cooldown_until: float = 0.0
        # VAD diagnostics — reset on each enter_armed, reported on finalize.
        # Helps diagnose heard_voice=False cases (mic too quiet? threshold
        # too high? Silero scoring poorly on the user's voice?).
        self._vad_max: float = 0.0
        self._vad_above: int = 0
        self._vad_below: int = 0
        self._vad_sum: float = 0.0
        self._rms_max: float = 0.0
        self._rms_above: int = 0

    # ── public API ───────────────────────────────────────────────────────

    def start(self) -> None:
        with self._stream_lock, self._lock:
            if self._state != S_STOPPED:
                return
            self._load_models()
            self._open_stream()
            self._set_state(S_LISTENING)

    def stop(self) -> None:
        with self._stream_lock:
            with self._lock:
                self._capture_request = None
                self._set_state(S_STOPPED)
            self._close_stream()

    def pause(self) -> None:
        """Stop listening for the wake word, and close the input stream so
        macOS clears the orange mic indicator. Buttons keep working: a press
        opens the mic for that one capture (see request_capture)."""
        with self._stream_lock:
            with self._lock:
                if self._state in (S_PAUSED, S_STOPPED):
                    return
                self._command_chunks = []
                self._capture_request = None
                self._set_state(S_PAUSED)
            self._close_stream()
            with self._lock:
                # The last callback may have armed while we were closing.
                # Without a stream that capture would never end.
                self._set_state(S_PAUSED)

    def resume(self) -> bool:
        """Listen for the wake word again. Returns False if the input device
        could not be reopened — the listener stays PAUSED so the caller can
        tell the user instead of leaving a dead 'listening' state behind."""
        with self._stream_lock:
            if not self.is_paused:
                return True
            try:
                self._open_stream()
            except Exception:
                logger.exception("resume: could not reopen the input stream")
                _log("resume failed — input stream could not be reopened")
                # State is unchanged (still PAUSED), but re-emit so the UI
                # repaints the paused label/icon after the failed click.
                self._emit_state()
                return False
            with self._lock:
                # A button capture may be running; it then ends in LISTENING.
                self._rest_state = S_LISTENING
                if self._state == S_PAUSED:
                    self._set_state(S_LISTENING)
            return True

    def cancel(self) -> None:
        """Drop the current command capture (if ARMED). In-flight workers
        from already-finalized utterances continue — STT/LLM calls aren't
        cleanly cancellable mid-flight."""
        with self._lock:
            if self._state == S_ARMED:
                # Defer the actual reset to the next audio callback so the
                # state machine has a single owner.
                self._cancel_armed = True

    def request_capture(self, match: TriggerMatch | None = None) -> bool:
        """Start a capture as if the wake word had fired — or, if one is
        already in progress, finish it now. This is the push-button path:
        a mouse button that means "dictate" passes the dictation skill's
        match, so the long capture profile applies from the first sample
        and nothing has to recognise a spoken trigger; a button that means
        "command" passes None and lets prefix detection + classification
        decide, exactly as after a wake word.

        Second press while ARMED stops the capture early, which is what
        a long dictation wants: stop when you are done, not after four
        seconds of silence.

        Pausing only turns the wake word off. A press while PAUSED opens the
        mic for this one capture and closes it afterwards. Opening takes a
        moment, so it happens on a thread: the caller is an event-tap
        callback. Returns False only when the listener is stopped."""
        with self._lock:
            if self._state == S_STOPPED:
                return False
            self._capture_request = (match,)
            paused = self._state == S_PAUSED
            self._mic_wait_until = time.monotonic() + _MIC_LIVE_TIMEOUT_S
        if paused:
            threading.Thread(target=self._open_for_capture, daemon=True).start()
        return True

    def set_button_held(self, held: bool) -> None:
        """While held, a pause in speech does not end the capture."""
        self._button_held = held

    def finish_capture(self) -> None:
        """Finish the capture in progress, if any. Unlike a second
        `request_capture`, this never starts one: a capture that already
        ended on its own (max length) must not turn the release of the
        button into a fresh recording of nobody."""
        with self._lock:
            if self._state == S_ARMED or self._capture_request is not None:
                self._finish_request = True

    @property
    def state(self) -> str:
        return self._state

    @property
    def is_paused(self) -> bool:
        """Whether the wake word is off, also during a button capture."""
        with self._lock:
            return self._state == S_PAUSED or (
                self._state == S_ARMED and self._rest_state == S_PAUSED
            )

    # ── internals ────────────────────────────────────────────────────────

    def _load_models(self) -> None:
        if self._oww is None:
            from openwakeword import utils as oww_utils
            from openwakeword.model import Model

            try:
                oww_utils.download_models([self._wake_word])
            except Exception:
                logger.exception("openWakeWord model download failed (may be cached)")
            # vad_threshold here is openWakeWord's built-in noise gate; it
            # only suppresses spurious wake-word fires on silence.
            self._oww = Model(
                wakeword_models=[self._wake_word],
                inference_framework="onnx",
                vad_threshold=0.3,
            )
        try:
            self._vad.load()
        except Exception:
            logger.exception("Silero VAD load failed; commands will rely on timeout")

    def _set_state(self, state: str) -> None:
        prev = self._state
        self._state = state
        if prev != state:
            self._emit_state()

    def _emit_state(self) -> None:
        """Fire on_state_change with the current state and inflight count.
        Call directly when only the inflight count changes (state stays the
        same) so the UI can update its 'N processing' label."""
        try:
            self._on_state_change(self._state, self._inflight)
        except Exception:
            logger.exception("on_state_change callback failed")

    def _new_stream(self) -> sd.InputStream:
        return sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=OWW_FRAME,
            callback=self._audio_callback,
        )

    @staticmethod
    def _reinit_portaudio() -> None:
        """Force PortAudio to re-enumerate CoreAudio devices.

        PortAudio snapshots the device list at Pa_Initialize() (which
        sounddevice does once, at import) and never refreshes it. That
        snapshot goes stale whenever a device object is destroyed and
        recreated underneath us — most commonly a Bluetooth headset
        flipping between its HFP (mic) and A2DP (playback-only) profiles,
        which is triggered by exactly the thing pause() does: closing the
        input stream. The cached AudioObjectID is then dead, and the next
        open fails with '!obj' -> Audio Unit -10851 -> PaErrorCode -9986.
        """
        try:
            sd.stop()  # release sounddevice's shared playback stream, if any
        except Exception:
            logger.debug("sd.stop() before PortAudio re-init failed", exc_info=True)
        sd._terminate()
        sd._initialize()

    def _open_stream(self) -> None:
        """Open the mic stream, escalating through two distinct failures.

        Both are real and they need different remedies, so the retry ladder
        tries the cheap one first:

        1. **Transient AUHAL release.** macOS PortAudio does not fully
           release the input AudioUnit synchronously on close, so a reopen
           immediately after pause() can fail with paInternalError. A short
           sleep covers that window.
        2. **Stale device list.** PortAudio snapshots the CoreAudio device
           list at Pa_Initialize() (sounddevice does that once, at import)
           and never refreshes it. A Bluetooth headset flipping HFP↔A2DP —
           which closing the input stream is exactly what triggers —
           destroys and recreates the device object, so the cached
           AudioObjectID is dead: '!obj' -> Audio Unit -10851 -> -9986.
           No amount of waiting fixes this; only re-enumerating does.

        The reported symptom that motivated this — three separate menu
        clicks minutes apart, all failing identically — is case 2, since a
        transient window would have cleared between clicks. Case 1 is still
        worth covering: it is cheap, and it is the failure the earlier
        (unmerged) fix attempt on this bug diagnosed.
        """
        if self._stream is not None:
            return
        last: Exception | None = None
        for attempt in range(_OPEN_STREAM_RETRIES):
            try:
                stream = self._new_stream()
                stream.start()
                self._stream = stream
                return
            except sd.PortAudioError as exc:
                last = exc
                if attempt == _OPEN_STREAM_RETRIES - 1:
                    break
                # First failure: assume the transient AudioUnit window.
                # Second: assume a stale device list and re-enumerate.
                if attempt == 0:
                    _log("input stream open failed; waiting for AudioUnit release")
                    time.sleep(_OPEN_STREAM_RETRY_DELAY_S)
                else:
                    _log("input stream still failing; re-initialising PortAudio")
                    logger.warning("re-initialising PortAudio after open failure", exc_info=True)
                    self._reinit_portaudio()
        assert last is not None
        raise last

    def _open_for_capture(self) -> None:
        """Open the mic for a button pressed while paused. The pending
        request is picked up by the first audio callback."""
        with self._stream_lock:
            with self._lock:
                if self._capture_request is None and self._state != S_ARMED:
                    return
            started = time.monotonic()
            try:
                self._open_stream()
            except Exception:
                logger.exception("button: could not open the input stream")
                _log("button: capture failed — input stream could not be opened")
                with self._lock:
                    self._capture_request = None
                    self._finish_request = False
                    self._set_state(S_PAUSED)
                if self._on_mic_error is not None:
                    self._on_mic_error()
                return
            _log(f"button: mic opened while paused in {time.monotonic() - started:.2f}s")

    def _return_to_rest(self) -> None:
        """End of a capture (caller holds _lock). Runs in the audio callback,
        which cannot close its own stream, so that goes to a thread."""
        self._set_state(self._rest_state)
        if self._rest_state == S_PAUSED:
            threading.Thread(target=self._close_if_paused, daemon=True).start()

    def _close_if_paused(self) -> None:
        with self._stream_lock:
            with self._lock:
                # Pressed again, or resumed, before this thread got here.
                if self._state != S_PAUSED or self._capture_request is not None:
                    return
            self._close_stream()

    def _close_stream(self) -> None:
        if self._stream is None:
            return
        try:
            self._stream.stop()
            self._stream.close()
        finally:
            self._stream = None

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        if status:
            logger.debug("sd input status: %s", status)
        chunk = indata[:, 0].copy()
        if self._capture_request is not None:
            if self._state == S_PAUSED and not self._mic_is_live(chunk):
                return
            self._apply_capture_request(chunk)
            return
        if self._finish_request:
            self._finish_request = False
            if self._state == S_ARMED:
                self._command_chunks.append(chunk)
                _log("button: released, stop capture")
                self._finalize_command(reason="button")
                return
        state = self._state
        if state == S_LISTENING:
            self._tick_listening(chunk)
        elif state == S_ARMED:
            self._tick_armed(chunk)

    def _tick_listening(self, chunk: np.ndarray) -> None:
        if self._oww is None:
            return
        i16 = (np.clip(chunk, -1.0, 1.0) * 32767.0).astype(np.int16)
        try:
            scores = self._oww.predict(i16)
        except Exception:
            logger.exception("openWakeWord predict failed")
            return
        score = scores.get(self._wake_word, 0.0)
        # Log near-misses so the user can tune `wake.threshold` empirically.
        # 0.05 is permissive enough to surface even quiet attempts; if the
        # log shows nothing during a session, the mic is silent.
        if score >= 0.05:
            _log(f"score={score:.2f} (threshold={self._wake_threshold:.2f})")
        if score < self._wake_threshold:
            return
        if time.monotonic() < self._wake_cooldown_until:
            _log(f"wake suppressed (cooldown) score={score:.2f}")
            self._datalog.wake_suppressed(score=score)
            return
        _log(f"wake fired score={score:.2f}")
        self._enter_armed(chunk, score)

    def _mic_is_live(self, chunk: np.ndarray) -> bool:
        """Whether a capture that had to open the mic can start now. If the
        button was let go before that, drops the request: nothing was heard,
        and transcribing silence makes up words."""
        with self._lock:
            if self._finish_request:
                self._finish_request = False
                self._capture_request = None
                _log("button: released before the mic was live, nothing captured")
                self._rest_state = S_PAUSED
                self._return_to_rest()
                return False
        return bool(np.any(chunk)) or time.monotonic() >= self._mic_wait_until

    def _apply_capture_request(self, chunk: np.ndarray) -> None:
        """Audio-thread half of request_capture()."""
        with self._lock:
            request, self._capture_request = self._capture_request, None
            state = self._state
        if request is None:
            return
        (match,) = request
        if state == S_ARMED:
            self._command_chunks.append(chunk)
            _log("button: stop capture")
            self._finalize_command(reason="button")
        elif state in (S_LISTENING, S_PAUSED):
            name = (
                match.payload.get("skill_name")
                if match is not None and isinstance(match.payload, dict)
                else None
            )
            _log(f"button: start capture preset={name}")
            self._enter_armed(chunk, wake_score=0.0, preset=match)

    def _enter_armed(
        self,
        leading_chunk: np.ndarray,
        wake_score: float = 0.0,
        preset: TriggerMatch | None = None,
    ) -> None:
        with self._lock:
            # Allocate the utterance id used for joining all data-log events
            # (capture / stt / intent / dispatch) belonging to this command.
            self._current_uid = self._datalog.next_uid()
            self._current_wake_score = wake_score
            # Seed with the wake-word frame so we don't lose the syllable that
            # straddles the wake/command boundary if the user transitions fast.
            self._command_chunks = [leading_chunk]
            self._silence_started_at = None
            self._armed_started_at = time.monotonic()
            self._heard_voice = False
            self._cancel_armed = False
            self._vad.reset()
            self._vad_max = 0.0
            self._vad_above = 0
            self._vad_below = 0
            self._vad_sum = 0.0
            self._rms_max = 0.0
            self._rms_above = 0
            # Reset trigger-detection state — each ARMED session gets a fresh
            # check, falling back to the default profile until/unless a
            # trigger is detected on the prefix.
            self._current_profile = self._default_profile
            self._matched = None
            self._prefix_fired = False
            if preset is not None:
                # The button already said what this is: apply its profile
                # now and skip prefix detection, which could only override
                # a decision the user made explicitly.
                self._current_profile = preset.profile
                self._matched = preset
                self._prefix_fired = True
            self._command_samples = len(leading_chunk)
            # Freeze clipboard/selection NOW — the factory only spawns a
            # daemon thread (never blocks this audio-callback path); the
            # dispatch thread waits on the result seconds later.
            self._snapshot = None
            if self._snapshot_factory is not None:
                try:
                    self._snapshot = self._snapshot_factory()
                except Exception:
                    logger.exception("context snapshot start failed")
            # Clear the wake-word model's prediction + mel-spectrogram state.
            # Without this, returning to LISTENING re-fires the wake word
            # immediately because the recent utterance audio is still in the
            # mel window. This is the fix for the beep-loop bug.
            if self._oww is not None:
                try:
                    self._oww.reset()
                except Exception:
                    logger.exception("openWakeWord reset failed")
            self._rest_state = self._state
            self._set_state(S_ARMED)
        self._play_beep(_BEEP_WAKE)

    def _tick_armed(self, chunk: np.ndarray) -> None:
        if self._cancel_armed:
            with self._lock:
                self._cancel_armed = False
                # Capture the partial audio + uid for the data log before
                # we clear state.
                cancelled_audio = (
                    np.concatenate(self._command_chunks)
                    if self._command_chunks
                    else np.array([], dtype=np.float32)
                )
                cancelled_uid = self._current_uid
                cancelled_wake = self._current_wake_score
                self._command_chunks = []
                self._wake_cooldown_until = time.monotonic() + _WAKE_COOLDOWN_S
                self._return_to_rest()
            _log("armed cancelled")
            peak = (
                float(np.max(np.abs(cancelled_audio)))
                if len(cancelled_audio) else 0.0
            )
            self._datalog.capture(
                uid=cancelled_uid,
                audio=cancelled_audio,
                reason="cancel",
                heard_voice=self._heard_voice,
                vad_max=self._vad_max,
                rms_max=self._rms_max,
                audio_peak=peak,
                wake_score=cancelled_wake,
            )
            return

        self._command_chunks.append(chunk)
        self._command_samples += len(chunk)

        # Trigger detection — fires once per ARMED session, after enough
        # audio has accumulated. Runs prefix-STT on a worker thread so the
        # audio callback isn't blocked. If the prefix matches a registered
        # trigger, the resulting CaptureProfile replaces the default mid-
        # flight (lenient silence/max for dictation, etc.) and the matched
        # payload threads through to dispatch.
        if (
            not self._prefix_fired
            and self._prefix_stt is not None
            and self._match_trigger is not None
            and self._heard_voice
            and self._command_samples >= self._prefix_trigger_samples
        ):
            self._prefix_fired = True
            audio_so_far = np.concatenate(self._command_chunks).copy()
            threading.Thread(
                target=self._run_trigger_detection,
                args=(audio_so_far,),
                daemon=True,
            ).start()

        # Cover the full 80ms chunk by running Silero VAD on two consecutive
        # 512-sample windows (state advances between them). Previously we only
        # saw the first 32ms, which would miss voice that landed in the latter
        # 48ms of the chunk and let _heard_voice stay False.
        p1 = self._vad.predict(chunk[:SILERO_FRAME])
        p2 = self._vad.predict(chunk[SILERO_FRAME : 2 * SILERO_FRAME])
        prob = max(p1, p2)
        now = time.monotonic()

        # Energy-based fallback — runs alongside Silero so we still finalize
        # promptly when VAD silently fails on the user's mic profile.
        rms = float(np.sqrt(np.mean(chunk * chunk)))

        # Track VAD + RMS distribution so the finalize log can explain
        # heard_voice=False outcomes (silent capture, mic gain, threshold).
        if prob > self._vad_max:
            self._vad_max = prob
        self._vad_sum += prob
        if prob >= _COMMAND_VAD_THRESHOLD:
            self._vad_above += 1
        else:
            self._vad_below += 1
        if rms > self._rms_max:
            self._rms_max = rms
        if rms >= _COMMAND_RMS_FLOOR:
            self._rms_above += 1

        voiced = prob >= _COMMAND_VAD_THRESHOLD or rms >= _COMMAND_RMS_FLOOR
        if voiced:
            self._heard_voice = True
            self._silence_started_at = None
        elif self._button_held:
            self._silence_started_at = None
        elif self._heard_voice:
            if self._silence_started_at is None:
                self._silence_started_at = now
            elif now - self._silence_started_at >= self._current_profile.silence_s:
                self._finalize_command(reason="silence")
                return

        if (
            self._armed_started_at is not None
            and now - self._armed_started_at >= self._current_profile.max_s
        ):
            self._finalize_command(reason="timeout")

    def _finalize_command(self, reason: str = "silence") -> None:
        with self._lock:
            audio = (
                np.concatenate(self._command_chunks)
                if self._command_chunks
                else np.array([], dtype=np.float32)
            )
            self._command_chunks = []
            self._inflight += 1
            self._wake_cooldown_until = time.monotonic() + _WAKE_COOLDOWN_S
            uid = self._current_uid
            wake_score = self._current_wake_score
            # Snapshot match BEFORE state cleanup — _run_trigger_detection
            # may still be in flight and could try to set _matched after we
            # return to LISTENING. The state-check inside that worker drops
            # such late writes, but we still need a stable copy here.
            matched = self._matched
            snapshot = self._snapshot
            self._snapshot = None
            # Return to LISTENING immediately so a fresh wake word can fire
            # (after the cooldown) while this utterance is still in STT.
            # Or to PAUSED, if a button started this with the wake word off.
            self._return_to_rest()
        secs = len(audio) / SAMPLE_RATE if len(audio) else 0.0
        ticks = self._vad_above + self._vad_below
        vad_mean = self._vad_sum / ticks if ticks else 0.0
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        _log(
            f"finalize reason={reason} samples={len(audio)} ({secs:.2f}s) "
            f"heard_voice={self._heard_voice} "
            f"matched={matched.payload if matched else None} "
            f"vad[max={self._vad_max:.2f} mean={vad_mean:.2f} "
            f"above={self._vad_above}/{ticks} thr={_COMMAND_VAD_THRESHOLD:.2f}] "
            f"rms[max={self._rms_max:.3f} above={self._rms_above}/{ticks} "
            f"thr={_COMMAND_RMS_FLOOR:.3f}] audio_peak={peak:.3f}"
        )
        self._datalog.capture(
            uid=uid,
            audio=audio,
            reason=reason,
            heard_voice=self._heard_voice,
            vad_max=self._vad_max,
            rms_max=self._rms_max,
            audio_peak=peak,
            wake_score=wake_score,
        )
        self._play_beep(_BEEP_DONE)
        threading.Thread(
            target=self._dispatch_audio, args=(audio, uid, matched, snapshot),
            daemon=True,
        ).start()

    def _run_trigger_detection(self, prefix_audio: np.ndarray) -> None:
        """Run prefix-STT on the first chunk of the captured audio, match
        against the trigger registry, and apply the matched profile mid-
        capture. Runs on a worker thread — must not block the audio callback.

        If the capture has already finalized by the time we get a result,
        the state-check below silently drops the match (the callback
        signature still receives `matched=None` because _finalize already
        snapshotted)."""
        try:
            text = self._prefix_stt(prefix_audio) if self._prefix_stt else ""
        except Exception:
            logger.exception("prefix-STT failed")
            return
        if not text.strip():
            return
        try:
            match = self._match_trigger(text) if self._match_trigger else None
        except Exception:
            logger.exception("trigger match failed")
            return
        if match is None:
            _log(f"prefix={text!r} no trigger matched")
            # Persist the miss to the data log so we can later mine
            # prefixes the regex registry doesn't catch — the dataset
            # that drives upgrading to embedding/LLM classifier.
            try:
                with self._lock:
                    miss_uid = self._current_uid
                self._datalog.trigger_miss(
                    uid=miss_uid,
                    prefix_text=text,
                    prefix_duration_s=len(prefix_audio) / SAMPLE_RATE,
                    skill_count=self._registry_size_hint(),
                )
            except Exception:
                logger.exception("trigger_miss log write failed")
            return
        with self._lock:
            if self._state != S_ARMED:
                # Capture finalized before we got a result — too late to apply.
                return
            self._current_profile = match.profile
            self._matched = match
        _log(
            f"prefix={text!r} trigger matched: payload={match.payload} "
            f"profile=silence={match.profile.silence_s:.1f}s max={match.profile.max_s:.0f}s"
        )

    def _registry_size_hint(self) -> int:
        """Best-effort hint of how many skills were in the registry when
        the miss happened. Optional — purely informational, used to
        contextualize old miss events as the registry grows. Returns 0 if
        the consumer didn't expose a way to ask."""
        getter = getattr(self._match_trigger, "__self__", None)
        if getter is None:
            return 0
        skills = getattr(getter, "_skills", None)
        if skills is None:
            return 0
        try:
            return len(skills.names())
        except Exception:
            return 0

    def _dispatch_audio(
        self,
        audio: np.ndarray,
        uid: int,
        matched: TriggerMatch | None,
        snapshot: Any | None,
    ) -> None:
        try:
            # Resolve the wake-time snapshot into a plain dict before the
            # pipeline needs it. Worst case (synth-copy tier) finishes in
            # ~0.7s — STT alone takes longer, so this rarely waits at all.
            snap_data: dict | None = None
            if snapshot is not None:
                try:
                    snap_data = snapshot.wait(timeout=2.0)
                except Exception:
                    logger.exception("context snapshot wait failed")
            self._on_command_audio(audio, uid, matched, snap_data)
        except Exception:
            logger.exception("Command dispatch failed")
        finally:
            with self._lock:
                self._inflight = max(0, self._inflight - 1)
                self._emit_state()

    def _play_beep(self, tone: np.ndarray) -> None:
        try:
            sd.play(tone, samplerate=SAMPLE_RATE)
        except Exception:
            logger.exception("Beep playback failed")
