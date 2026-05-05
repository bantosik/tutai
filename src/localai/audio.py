"""Audio recording with sounddevice and Silero VAD for auto-stop."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

from localai.config import AudioConfig


class AudioRecorder:
    """Records audio from the microphone with optional VAD-based auto-stop.

    Usage:
        recorder = AudioRecorder(config)
        recorder.start()
        # ... user speaks ...
        audio = recorder.stop()  # returns float32 numpy array
    """

    def __init__(self, config: AudioConfig) -> None:
        self._config = config
        self._stream: sd.InputStream | None = None
        self._audio_queue: queue.Queue[np.ndarray] = queue.Queue()
        self._chunks: list[np.ndarray] = []
        self._recording = threading.Event()
        self._stop_event = threading.Event()
        self._vad_thread: threading.Thread | None = None
        self._vad_model = None

    def _ensure_vad(self) -> None:
        """Lazy-load Silero VAD ONNX model.

        Silero shipped two incompatible signatures over the years:
          - older  : inputs {input, h, c, sr}   with h,c shape (2,1,64)
          - newer  : inputs {input, state, sr}  with state shape (2,1,128)
        We introspect the model's input names so we work with whichever the
        user has cached locally (or the future GitHub HEAD pulls down)."""
        if self._vad_model is not None:
            return
        try:
            import onnxruntime as ort

            # Silero VAD ONNX model — downloaded on first use
            model_path = self._get_vad_model_path()
            self._vad_session = ort.InferenceSession(
                str(model_path), providers=["CPUExecutionProvider"]
            )
            input_names = {i.name for i in self._vad_session.get_inputs()}
            self._vad_uses_state = "state" in input_names
            self._vad_model = True
            self._reset_vad_state()
        except Exception:
            # VAD unavailable — recording will rely on manual stop only
            self._vad_model = False

    def _reset_vad_state(self) -> None:
        """Zero the recurrent state buffers between recordings."""
        if getattr(self, "_vad_uses_state", False):
            self._vad_state = np.zeros((2, 1, 128), dtype=np.float32)
        else:
            self._vad_h = np.zeros((2, 1, 64), dtype=np.float32)
            self._vad_c = np.zeros((2, 1, 64), dtype=np.float32)

    def _get_vad_model_path(self) -> Path:
        """Get or download the Silero VAD ONNX model."""
        cache_dir = Path("~/.local/share/localai/models").expanduser()
        cache_dir.mkdir(parents=True, exist_ok=True)
        model_path = cache_dir / "silero_vad.onnx"
        if not model_path.exists():
            import urllib.request

            url = "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
            print(f"Downloading Silero VAD model to {model_path}...")
            urllib.request.urlretrieve(url, model_path)
        return model_path

    def _run_vad(self, chunk: np.ndarray) -> float:
        """Run VAD on a single audio chunk, return speech probability."""
        if self._vad_model is not True:
            return 1.0  # assume speech if VAD unavailable

        # Silero VAD expects 512-sample chunks at 16kHz
        audio = chunk.flatten().astype(np.float32)
        if len(audio) != 512:
            return 1.0

        sr = np.array(self._config.sample_rate, dtype=np.int64)
        if self._vad_uses_state:
            ort_inputs = {
                "input": audio.reshape(1, -1),
                "state": self._vad_state,
                "sr": sr,
            }
            output, self._vad_state = self._vad_session.run(None, ort_inputs)
        else:
            ort_inputs = {
                "input": audio.reshape(1, -1),
                "h": self._vad_h,
                "c": self._vad_c,
                "sr": sr,
            }
            output, self._vad_h, self._vad_c = self._vad_session.run(None, ort_inputs)
        return float(output[0][0])

    def start(self) -> None:
        """Start recording from the microphone."""
        self._chunks.clear()
        self._stop_event.clear()
        self._recording.set()
        self._ensure_vad()

        # Reset VAD state
        if self._vad_model is True:
            self._reset_vad_state()

        self._stream = sd.InputStream(
            samplerate=self._config.sample_rate,
            channels=self._config.channels,
            dtype="float32",
            blocksize=512,  # 32ms at 16kHz — matches Silero VAD
            callback=self._audio_callback,
        )
        self._stream.start()

        # Start VAD monitoring thread
        self._vad_thread = threading.Thread(target=self._vad_loop, daemon=True)
        self._vad_thread.start()

    def stop(self) -> np.ndarray:
        """Stop recording and return the audio as a float32 numpy array."""
        self._stop_event.set()
        self._recording.clear()

        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

        # Drain remaining chunks from queue
        while not self._audio_queue.empty():
            try:
                self._chunks.append(self._audio_queue.get_nowait())
            except queue.Empty:
                break

        if not self._chunks:
            return np.array([], dtype=np.float32)

        return np.concatenate(self._chunks).flatten()

    def wait_for_stop(self) -> np.ndarray:
        """Block until VAD auto-stop or max duration, then return audio."""
        self._stop_event.wait(timeout=self._config.max_duration)
        return self.stop()

    @property
    def is_recording(self) -> bool:
        return self._recording.is_set()

    def _audio_callback(
        self, indata: np.ndarray, frames: int, time_info: object, status: sd.CallbackFlags
    ) -> None:
        """sounddevice callback — pushes audio chunks to the queue."""
        if self._recording.is_set():
            self._audio_queue.put(indata.copy())

    def _vad_loop(self) -> None:
        """Consume audio queue, run VAD, auto-stop after prolonged silence."""
        silence_start: float | None = None
        record_start = time.monotonic()

        while self._recording.is_set() and not self._stop_event.is_set():
            try:
                chunk = self._audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            self._chunks.append(chunk)

            # Check max duration
            if time.monotonic() - record_start >= self._config.max_duration:
                self._stop_event.set()
                break

            # Run VAD
            prob = self._run_vad(chunk)

            if prob < self._config.vad_threshold:
                if silence_start is None:
                    silence_start = time.monotonic()
                elif time.monotonic() - silence_start >= self._config.silence_duration:
                    # Prolonged silence — auto-stop
                    self._stop_event.set()
                    break
            else:
                silence_start = None
