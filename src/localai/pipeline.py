"""Wake-word voice dispatch pipeline.

When `LOCALAI_SERVER` is set, STT and LLM (used for intent classification)
are routed through that HTTP server instead of loading models in-process —
so the menu-bar app and the server can share one set of weights instead of
duplicating them in RAM/VRAM. The shim classes mirror the in-process
interfaces (`SpeechToText`, `LLMInference`) so the pipeline code itself
doesn't branch.
"""

from __future__ import annotations

import io
import logging
import re
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np


# ─── Micro-optimization regex shortcuts (sub-ms, hardcoded fast paths) ──
#
# Two reasons to bypass the gemma classifier:
#   1. The intent is so common that the ~300ms classify cost is wasteful
#      (open_app — >50% of voice commands).
#   2. The skill needs lenient capture profile from the start, so we must
#      decide before finalize (dictation — long-form transcribe to clipboard,
#      mid-flight profile switch is the whole reason it works).
#
# Everything else (translate, rephrase, summarize_clipboard, fix_grammar,
# explain_error, voice_note, future skills) goes through the gemma `choice`
# classifier post-STT. Adding a new skill = one markdown file, no regex.

_OPEN_APP_RE = re.compile(
    r"""^\s*
        (?:otwórz|otworz|uruchom|włącz|wlacz|otwiera|open|launch|start|run)
        \s+
        (?:(?:the|aplikację|aplikacje|app)\s+)?
        (.+?)
        (?:\s+(?:app|aplikację|aplikacje))?
        \s*[.!?]?\s*$""",
    re.IGNORECASE | re.VERBOSE,
)


def _open_app_shortcut(text: str) -> dict | None:
    """Try a regex-only open_app classification. Returns the intent dict
    if the input clearly looks like "<verb> <app>", else None.

    Misfires (e.g. "Otwórz drzwi") are tolerated — the dispatcher's existing
    bundle-id lookup + Spotlight fallback rejects unknown apps with a user
    notification, same way it would handle a Whisper typo today."""
    m = _OPEN_APP_RE.match(text)
    if m is None:
        return None
    app_name = m.group(1).strip()
    if not app_name:
        return None
    return {
        "intent": "open_app",
        "english": f"Open {app_name}",
        "params": {"app_name": app_name},
    }


# Dictation shortcut — runs in prefix-STT phase (mid-flight) so we can
# switch to lenient capture profile before silence detection truncates
# the user's long-form speech.
#
# The regex tolerates common Whisper mishears on short (~2s) audio:
#   - dykt*  → "dyktuj", "dyktuje", "dyktować", "dyktowanie"
#   - dukt*  → "Duktuj" (real-world miss observed on user audio)
#   - dikt*  → "Diktuj" / "Diktor" (similar mishear class)
#   - dekt*  → "dektuj" (further mishear class — vowel slot widened to [yiue])
#   - tykt*  → "Tyktuj" / "Tyktować" (D→T mishear, both are stops, observed)
# Plus a single short (≤5 char) leading hallucinated word — Whisper's LM-bias
# inserts plausible Polish words like "Pies"/"Tak"/"To" before the actual
# trigger when the prefix audio starts with quiet preroll. The 5-char cap
# keeps real command verbs like "Otwórz" out so "Otwórz dyktafon" doesn't
# false-trigger as dictation. Plus EN: dictate, dictation, "start dictation".
# Tolerance is essentially free (sub-microsecond regex) and a missed match
# means the user waits 30s for the default-profile timeout — a much worse
# failure mode than a rare false positive (which the LLM dispatch downstream
# gracefully handles).
_DICTATION_RE = re.compile(
    r"^\s*(?:\w{1,5}\s+)?"
    r"(?:[dt][yiue]kt\w*|dictat\w*|start\s+dictation)"
    r"\b[\s,:.\-]*",
    re.IGNORECASE,
)

from localai import client
from localai.client import get_server_url
from localai.config import AppConfig, ModelConfig
from localai.datalog import DataLoggerProtocol, NullLogger
from localai.llm import LLMInference
from localai.skills import SkillRegistry
from localai.stt import SpeechToText
from localai.timing import Phases, measure
from localai.wake_listener import TriggerMatch

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], None]


# ─── Remote shims (used when LOCALAI_SERVER is set) ──────────────────────


class _RemoteSTT:
    """Mirrors `SpeechToText` but ships audio to localai-server."""

    def __init__(self, server_url: str, config: ModelConfig) -> None:
        self._server = server_url
        self._config = config

    def load(self) -> None:
        # Server eager-loads on its own; nothing to do here.
        pass

    def transcribe(self, audio: np.ndarray | str | Path) -> str:
        if isinstance(audio, np.ndarray):
            if len(audio) == 0:
                return ""
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                path = tmp.name
            try:
                _write_wav(path, audio, sample_rate=16000)
                with measure("stt.transcribe", backend="remote") as m:
                    text = client.transcribe(
                        self._server,
                        path,
                        language=self._config.whisper_language,
                    )
                    m["chars"] = len(text)
                return text
            finally:
                Path(path).unlink(missing_ok=True)
        else:
            with measure("stt.transcribe", backend="remote") as m:
                text = client.transcribe(
                    self._server, audio, language=self._config.whisper_language
                )
                m["chars"] = len(text)
            return text

    @property
    def is_loaded(self) -> bool:
        return True


class _RemoteLLM:
    """Mirrors `LLMInference` but proxies to localai-server's /llm endpoint."""

    def __init__(self, server_url: str, config: ModelConfig) -> None:
        self._server = server_url
        self._config = config

    def load(self) -> None:
        pass

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> str:
        with measure("llm.generate", backend="remote") as m:
            text = client.llm(
                self._server,
                prompt,
                system=system_prompt or None,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            m["chars"] = len(text)
        return text

    @property
    def is_loaded(self) -> bool:
        return bool(self._config.llm_model)


def _write_wav(path: str, audio: np.ndarray, sample_rate: int) -> None:
    """Persist a float32 mono numpy array as a 16-bit PCM WAV."""
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())


def _decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """Decode 16-bit PCM WAV bytes into (float32 array, sample_rate)."""
    with wave.open(io.BytesIO(data), "rb") as wav:
        sr = wav.getframerate()
        n = wav.getnframes()
        raw = wav.readframes(n)
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return audio, sr


# ─── Audio cues ──────────────────────────────────────────────────────────


def _play_sound_async(path: str) -> None:
    """Fire-and-forget afplay on a system sound file.

    Empty `path` = silent (config can opt out per-event). Runs afplay in
    a daemon thread with .wait() so we can log the exit code — the
    earlier Popen-and-forget form silently swallowed audio-routing
    failures (afplay returning non-zero, child SIGPIPE, etc.). Threading
    keeps it non-blocking from the dispatcher's perspective.
    """
    if not path:
        return

    def _run() -> None:
        try:
            proc = subprocess.run(
                ["afplay", path],
                capture_output=True, text=True, timeout=5.0, check=False,
            )
            if proc.returncode != 0 or proc.stderr:
                logger.warning(
                    "afplay %s rc=%d stderr=%r",
                    path, proc.returncode, (proc.stderr or "")[:200],
                )
            else:
                logger.info("afplay %s done", path)
        except Exception:
            logger.exception("afplay failed for %s", path)

    threading.Thread(target=_run, daemon=True, name="cue-sound").start()


def _speak_async(server_url: str, text: str) -> None:
    """Synthesize `text` via the server's /tts endpoint and play it.

    Runs in a daemon thread so the dispatcher returns immediately — TTS
    round-trip plus playback can be 1-3s on a long sentence and we don't
    want to hold the pipeline lock or block other UI updates on it.
    afplay runs blocking inside that worker, which is fine.
    """
    if not text or not server_url:
        return

    def _run() -> None:
        try:
            with measure("skill.speak", chars=len(text)) as m:
                wav_bytes = client.tts_to_bytes(server_url, text)
                m["bytes"] = len(wav_bytes)
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                f.write(wav_bytes)
                tmp_path = f.name
            try:
                proc = subprocess.run(
                    ["afplay", tmp_path],
                    capture_output=True, text=True, timeout=30.0, check=False,
                )
                if proc.returncode != 0 or proc.stderr:
                    logger.warning(
                        "afplay tts rc=%d stderr=%r",
                        proc.returncode, (proc.stderr or "")[:200],
                    )
                else:
                    logger.info("afplay tts done bytes=%d", len(wav_bytes))
            finally:
                Path(tmp_path).unlink(missing_ok=True)
        except Exception:
            logger.exception("TTS playback failed")

    threading.Thread(target=_run, daemon=True, name="tts-speak").start()


# ─── Pipeline ─────────────────────────────────────────────────────────────


class Pipeline:
    """STT → intent classification → dispatch on a pre-recorded audio buffer.

    Audio capture lives in `WakeListener`; this class only handles what
    happens after a complete utterance is in hand.
    """

    def __init__(
        self, config: AppConfig, data_logger: DataLoggerProtocol | None = None,
        skills: SkillRegistry | None = None,
    ) -> None:
        self.config = config
        self.server_url = get_server_url()
        if self.server_url:
            logger.info("Pipeline routing through server: %s", self.server_url)
            self.stt: SpeechToText | _RemoteSTT = _RemoteSTT(self.server_url, config.models)
            self.llm: LLMInference | _RemoteLLM = _RemoteLLM(self.server_url, config.models)
        else:
            self.stt = SpeechToText(config.models)
            self.llm = LLMInference(config.models)
        self._lock = threading.Lock()
        self._loading_complete = threading.Event()
        self._datalog = data_logger or NullLogger()
        # Skill registry — owns the trigger table and the file watcher.
        # Caller can inject a pre-built one for tests; the default loads
        # from the package's skills_builtin/ + ~/.config/localai/skills/.
        self._skills = skills if skills is not None else SkillRegistry()

    # ─── Trigger detection hooks (consumed by WakeListener) ─────────────
    #
    # These are deliberately small adapters around the existing STT backend
    # and the module-level trigger table. WakeListener stays naive — it
    # just calls these and threads the resulting TriggerMatch through to
    # process_command at finalize.

    def prefix_stt(self, audio: np.ndarray) -> str:
        """Transcribe a short prefix of an in-progress utterance. Same STT
        path as the final-pass transcription, just on a smaller buffer."""
        try:
            return self.stt.transcribe(audio)
        except Exception:
            logger.exception("prefix_stt failed")
            return ""

    def match_trigger(self, prefix_text: str) -> TriggerMatch | None:
        """Mid-flight micro-optimization for dictation. Sub-millisecond
        regex check on the prefix-STT result; matches `dyktu*` / `dictat*` /
        `start dictation`. On hit: switch capture to lenient profile
        (silence 4s, max 180s) so long-form speech with mid-utterance
        pauses doesn't get truncated by the default silence detector.

        Every other skill goes through the gemma `choice` classifier in
        `_classify_intent_with_path` after full STT — natural-language
        match, no regex tuning per skill, scales with skill count.

        Returns None for anything that's not dictation. The caller
        (WakeListener) keeps the default profile and proceeds normally;
        post-STT classification will handle the actual skill dispatch.
        """
        m = _DICTATION_RE.match(prefix_text)
        if m is None:
            return None
        skill = self._skills.get("dictation")
        if skill is None:
            # Registry doesn't have dictation loaded — bail rather than
            # synthesize a fake skill. Falls through to gemma post-STT,
            # which will return "none" and legacy intent will handle.
            return None
        return TriggerMatch(
            profile=skill.capture,
            payload={
                "skill_name": skill.name,
                "dispatch": dict(skill.dispatch),
                "permissions": list(skill.permissions),
                "pattern": _DICTATION_RE,
                "prefix_match": m.group(0),
                "body": skill.body,
                "backend": skill.backend,
            },
        )

    def load_models(self, on_status: StatusCallback | None = None) -> None:
        """Prepare models. In server mode, poll /health with exponential
        backoff (1s → 10s cap) until it responds — keeps the menu app
        alive when it boots before the server, when both restart together,
        or when the server briefly goes down mid-session. The wake listener
        is gated on this completing, so it only starts once the server is
        actually reachable.

        In-process mode loads everything up-front (no retry — local model
        load failures are deterministic, retrying won't help)."""
        if self.server_url:
            if on_status:
                on_status(f"Connecting to {self.server_url}...")
            backoff = 1.0
            attempt = 0
            while True:
                attempt += 1
                try:
                    client.health(self.server_url)
                    break
                except Exception as exc:
                    if attempt == 1:
                        # First failure: log loud once. Subsequent failures
                        # stay quiet so a long server outage doesn't flood
                        # /tmp/localai-app.log.
                        logger.warning(
                            "Server %s not reachable (%s); retrying with backoff",
                            self.server_url, exc,
                        )
                    if on_status:
                        on_status(f"Waiting for server… (retry {attempt})")
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 10.0)
            if attempt > 1:
                logger.info("Server reachable after %d attempts", attempt)
            self._loading_complete.set()
            if on_status:
                on_status("Ready (server)")
            return

        steps: list[tuple[str, Callable[[], None]]] = [
            ("Loading Whisper model...", self.stt.load),
        ]
        if self.config.models.llm_model:
            steps.append(("Loading LLM model...", self.llm.load))

        for msg, loader in steps:
            if on_status:
                on_status(msg)
            try:
                loader()
            except Exception:
                logger.exception(f"Failed: {msg}")
                if on_status:
                    on_status(f"Error: {msg}")
                return

        self._loading_complete.set()
        if on_status:
            on_status("Ready")

    def process_command(
        self,
        audio: np.ndarray,
        on_status: StatusCallback | None = None,
        uid: int = -1,
        match: TriggerMatch | None = None,
    ) -> None:
        """STT → (intent → dispatch | trigger short-circuit) on a pre-captured
        float32 audio buffer.

        `uid` is the per-utterance id minted by WakeListener; it joins
        all data-log events for this command. Pass -1 (default) to skip
        data logging for ad-hoc calls.

        `match` is the TriggerMatch detected by WakeListener during prefix-
        STT (None if no trigger matched). When set, intent classification
        is skipped entirely — the trigger payload directly determines the
        action.
        """
        with self._lock:
            phases = Phases("dispatch")

            if len(audio) == 0:
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            if on_status:
                on_status("Transcribing...")

            stt_t0 = time.monotonic()
            try:
                with phases.step("stt"):
                    text = self.stt.transcribe(audio)
            except Exception:
                logger.exception("Transcription failed")
                phases.finish()
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: transcription")
                return
            stt_ms = (time.monotonic() - stt_t0) * 1000.0
            self._datalog.stt(
                uid=uid, text=text, duration_ms=stt_ms,
                backend="remote" if self.server_url else "local",
            )

            if not text.strip():
                phases.finish()
                if on_status:
                    on_status("Ready")
                return

            logger.info(f"User said: {text}")

            # ─── Mid-flight match short-circuit ─────────────────────────
            # Wake listener detected a fast-path trigger during capture
            # (today: dictation). We already know the action — skip every
            # classifier and dispatch directly.
            if match is not None:
                self._dispatch_trigger(text, match, uid, on_status, phases)
                return

            if on_status:
                on_status("Classifying...")

            intent_t0 = time.monotonic()
            try:
                with phases.step("intent"):
                    intent_data, intent_path = self._classify_intent_with_path(text)
            except Exception:
                logger.exception("Intent classification failed")
                phases.finish()
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: intent")
                return
            intent_ms = (time.monotonic() - intent_t0) * 1000.0

            intent_name = intent_data.get("intent", "unknown") or "unknown"
            params = intent_data.get("params", {}) or {}
            english = intent_data.get("english", text) or text
            logger.info(f"Intent: {intent_name} params={params}")
            self._datalog.intent(
                uid=uid, text=text, intent=intent_name, english=english,
                params=params, path=intent_path, duration_ms=intent_ms,
            )

            # ─── Skill match from gemma classifier ──────────────────────
            # `_classify_intent_with_path` returned intent='skill' with a
            # populated `skill_match` payload — route through the same
            # dispatch path as mid-flight matches. Skips the rest of the
            # legacy HANDLERS dispatch.
            if intent_name == "skill" and "skill_match" in intent_data:
                self._dispatch_trigger(
                    text, intent_data["skill_match"], uid, on_status, phases,
                )
                return

            if on_status:
                on_status(f"Dispatching: {intent_name}...")

            # Imported lazily so the dispatcher's logging side-effects (file
            # handler, etc.) don't run unless we actually use it.
            from localai.cli_dispatch import HANDLERS, _notify, handle_unknown

            dispatch_t0 = time.monotonic()
            try:
                with phases.step("dispatch", intent=intent_name):
                    handler = HANDLERS.get(intent_name)
                    if handler is None:
                        handle_unknown(intent_name, english)
                        phases.finish()
                        self._datalog.dispatch(
                            uid=uid, intent=intent_name, ok=False,
                            result=f"unknown intent: {intent_name}",
                            duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                        )
                        _play_sound_async(self.config.feedback.sound_error)
                        if on_status:
                            on_status(f"Unknown: {intent_name}")
                        return
                    result = handler(params)
            except Exception as exc:
                logger.exception("Dispatch failed")
                _notify("LocalAI: action failed", str(exc))
                phases.finish()
                self._datalog.dispatch(
                    uid=uid, intent=intent_name, ok=False, result=str(exc),
                    duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                )
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: dispatch")
                return

            _notify("LocalAI", english or result)
            self._datalog.dispatch(
                uid=uid, intent=intent_name, ok=True, result=str(result),
                duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
            )
            phases.finish()
            _play_sound_async(self.config.feedback.sound_done)
            if on_status:
                on_status(f"Done: {intent_name}")

    def _dispatch_trigger(
        self,
        text: str,
        match: TriggerMatch,
        uid: int,
        on_status: StatusCallback | None,
        phases: Phases,
    ) -> None:
        """Short-circuit dispatch path for skill-trigger-matched utterances.

        The trigger was detected on the prefix during capture, so we know
        the action without consulting any LLM. We strip the trigger prefix
        from the full transcript and dispatch the remainder according to
        the skill's `dispatch.kind` declared in its frontmatter.

        Permissions are checked but currently only logged as warnings —
        once the skill ecosystem grows and a marketplace is in scope, this
        becomes a hard refuse on missing permissions.
        """
        from localai.cli_dispatch import HANDLERS, _notify
        from localai.skills import required_permissions

        payload = match.payload or {}
        skill_name = payload.get("skill_name", "?")
        dispatch_spec = payload.get("dispatch", {}) or {}
        kind = dispatch_spec.get("kind", "unknown")
        permissions = set(payload.get("permissions", []))
        intent_label = f"skill:{skill_name}"

        # Permission check — warn (don't refuse) for now. Logged so audit
        # trail in events.jsonl shows when a skill ran without declaring
        # what it needed.
        missing = required_permissions(dispatch_spec) - permissions
        if missing:
            logger.warning(
                "skill %s dispatch=%s missing permissions: %s",
                skill_name, kind, sorted(missing),
            )

        pattern: re.Pattern[str] | None = payload.get("pattern")
        body = pattern.sub("", text, count=1).strip() if pattern else text.strip()

        # Empty-body short-circuit applies only to the input-driven kinds.
        # An LLM skill might be triggered with no body if the user said just
        # the trigger phrase ("rephrase to" with empty clipboard) — those
        # we still let through so the LLM can complain politely.
        if not body and kind in ("note", "dictation"):
            phases.finish()
            self._datalog.dispatch(
                uid=uid, intent=intent_label, ok=False,
                result="empty body after trigger prefix", duration_ms=0.0,
            )
            if on_status:
                on_status("Empty body")
            _notify("LocalAI", "Nic do zapisania (sam trigger).")
            return

        # `spoke` defaults False; only LLM skills with `speak` in `output:`
        # set it. Caller uses it to suppress the done-cue sound (the spoken
        # response is the indicator).
        spoke = False
        dispatch_t0 = time.monotonic()
        try:
            with phases.step("dispatch", intent=intent_label):
                if kind == "note":
                    title = f"Voice note {datetime.now().strftime('%Y-%m-%d %H:%M')}"
                    result = HANDLERS["note"]({"title": title, "body": body})
                    _notify(f"LocalAI: {skill_name}", body[:80])
                elif kind == "dictation":
                    subprocess.run(["pbcopy"], input=body, text=True, check=False)
                    result = f"copied {len(body)} chars to clipboard"
                    _notify(f"LocalAI: {skill_name}", body[:80])
                elif kind == "llm":
                    result, spoke = self._handle_llm_skill(
                        skill_name=skill_name,
                        dispatch_spec=dispatch_spec,
                        backend=payload.get("backend"),
                        prompt_template=payload.get("body", "") or "",
                        transcript_body=body,
                    )
                    # _handle_llm_skill routes the response to its declared
                    # output sinks (clipboard / notification / speak) and
                    # returns (status_for_log, spoke_flag).
                else:
                    raise RuntimeError(
                        f"skill {skill_name!r} declared unknown dispatch kind: {kind!r}"
                    )
        except Exception as exc:
            logger.exception("Trigger dispatch failed")
            _notify("LocalAI: action failed", str(exc))
            phases.finish()
            self._datalog.dispatch(
                uid=uid, intent=intent_label, ok=False, result=str(exc),
                duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
            )
            _play_sound_async(self.config.feedback.sound_error)
            if on_status:
                on_status("Error: dispatch")
            return

        self._datalog.dispatch(
            uid=uid, intent=intent_label, ok=True, result=str(result),
            duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
        )
        phases.finish()
        if not spoke:
            _play_sound_async(self.config.feedback.sound_done)
        if on_status:
            on_status(f"Done: {skill_name}")

    def _handle_llm_skill(
        self,
        *,
        skill_name: str,
        dispatch_spec: dict,
        backend: str | None,
        prompt_template: str,
        transcript_body: str,
    ) -> tuple[str, bool]:
        """Execute an LLM-driven skill: collect declared inputs, render
        the prompt template, call the LLM, route the response to the
        configured output sinks. Returns `(status, spoke)` where `status`
        is a one-line summary for the dispatch log and `spoke` is True
        when the skill dispatched audio output via /tts (caller uses
        this to suppress the success-cue sound, since the spoken response
        is itself the indicator).

        Inputs available via `inputs:` in skill frontmatter:
          - `transcript`  — the user's words after the trigger prefix
          - `clipboard`   — current pbpaste content
          - `frontmost`   — name of frontmost macOS app (osascript)
        Output sinks via `output:` (combine with `+`):
          - `clipboard`     — pbcopy the response
          - `notification`  — show response in macOS notification (≤200 chars)
          - `speak`         — synthesize via Piper (server /tts) and play
          - (extensible: append-to-vault — TODO)
        """
        from localai.cli_dispatch import _notify

        inputs_spec = list(dispatch_spec.get("inputs", []) or [])
        output_spec = str(dispatch_spec.get("output", "notification") or "notification")

        # Collect inputs declared by the skill. Only the requested ones
        # are populated — saves a pbpaste / osascript call when the skill
        # doesn't need that context.
        context: dict[str, str] = {"transcript": transcript_body}
        if "clipboard" in inputs_spec:
            try:
                cp = subprocess.run(
                    ["pbpaste"], capture_output=True, text=True,
                    timeout=2.0, check=False,
                )
                context["clipboard"] = cp.stdout or ""
            except Exception:
                logger.exception("pbpaste failed for skill %s", skill_name)
                context["clipboard"] = ""
        if "frontmost" in inputs_spec:
            try:
                fm = subprocess.run(
                    ["osascript", "-e",
                     'tell application "System Events" to get name of first '
                     'application process whose frontmost is true'],
                    capture_output=True, text=True, timeout=2.0, check=False,
                )
                context["frontmost"] = (fm.stdout or "").strip()
            except Exception:
                logger.exception("frontmost lookup failed for skill %s", skill_name)
                context["frontmost"] = ""

        # Render template — every {key} placeholder gets substituted with
        # the corresponding context value. Missing keys leave the
        # placeholder untouched so the LLM sees what wasn't provided.
        prompt = prompt_template
        for key, value in context.items():
            prompt = prompt.replace("{" + key + "}", value)

        if not self.server_url:
            raise RuntimeError(
                "LLM dispatch requires server mode (LOCALAI_SERVER must be set)"
            )

        # Call LLM. `backend` (from skill frontmatter) → (model_id, backend_route)
        # via `_resolve_skill_backend`. (None, None) → server default (32B).
        # ("gemma-...", None) → small local model on the same llama-server/oMLX.
        # ("claude-haiku-...", "haiku") → Anthropic Messages API (cloud).
        model_override, backend_route = self._resolve_skill_backend(backend)
        response = client.llm(
            self.server_url,
            prompt=prompt,
            system=None,
            max_tokens=1000,
            temperature=0.0,
            model=model_override,
            backend=backend_route,
        ).strip()

        # Route to output sinks. Notification copy carries the response
        # itself for `notification` sinks; for clipboard-only sinks the
        # notification is a brief confirmation. `speak` fires TTS in a
        # daemon thread so we return without waiting on audio playback.
        if "clipboard" in output_spec:
            try:
                subprocess.run(
                    ["pbcopy"], input=response, text=True,
                    timeout=2.0, check=False,
                )
            except Exception:
                logger.exception("pbcopy failed for skill %s", skill_name)
        if "notification" in output_spec or output_spec == "notification":
            preview = response[:200]
            _notify(f"LocalAI: {skill_name}", preview)
        elif output_spec == "clipboard":
            # Clipboard-only: still flash a brief notification with a tiny
            # preview so the user knows it's done.
            _notify(f"LocalAI: {skill_name}", response[:80])

        spoke = False
        if "speak" in output_spec:
            _speak_async(self.server_url or "", response)
            spoke = True

        # Return summary + spoke flag. Don't dump the full LLM response —
        # events.jsonl doesn't need to mirror what already lives in the
        # clipboard / notification / TTS sinks.
        return f"output={output_spec} chars={len(response)}", spoke

    def _resolve_skill_backend(self, backend: str | None) -> tuple[str | None, str | None]:
        """Map a skill's `backend:` label to (model_id, backend_route) sent
        to /llm. backend_route picks the server-side branch:
          - None  → existing path (cached LLMInference or model-override
                    over the local OpenAI-compatible server)
          - "haiku" → Anthropic Messages API

        Known labels:
          - None / "default"  → (None, None)               server's default 32B
          - "gemma"           → (intent_fast_model, None)  small local model
          - "haiku"           → (haiku_model, "haiku")     Anthropic cloud
          - anything else     → (literal, None)            pin a specific local build
        """
        if not backend or backend == "default":
            return (None, None)
        if backend == "gemma":
            return (self.config.models.llm_intent_fast_model or None, None)
        if backend == "haiku":
            return (self.config.models.llm_haiku_model or None, "haiku")
        return (backend, None)

    def _classify_intent_with_path(self, text: str) -> tuple[dict, str]:
        """Three-layer post-STT classification:

          1. `_open_app_shortcut` — regex micro-opt for the most common
             intent (`Otwórz X`). Sub-millisecond, deterministic, no LLM.
          2. gemma `choice` over loaded skill names + 'none' (~300ms warm).
             If a skill is picked, the caller dispatches via
             `_dispatch_trigger` (skill-aware path). On 'none', falls
             through to the legacy intent classifier.
          3. `/intent_fast` (gemma classify + structured outputs for
             params) → /intent (32B fallback) → HANDLERS dispatch. The
             pre-skills classifier vocabulary (note, calendar, reminder,
             ...) for everything that isn't a registered skill.

        Returns (intent_dict, path_label). When the intent_dict has
        `intent: 'skill'` with a populated `skill: {...}` payload, the
        caller routes through `_dispatch_trigger` instead of HANDLERS.
        """
        # Layer 1: regex shortcut for open_app
        shortcut = _open_app_shortcut(text)
        if shortcut is not None:
            logger.info("intent shortcut: open_app app_name=%r", shortcut["params"]["app_name"])
            return shortcut, "shortcut"

        # Layer 2: gemma classify over skill registry. Cheap to skip
        # entirely if there's no server (in-process mode never had a
        # gemma fast path), so this lights up only in the typical
        # menu-bar+server setup.
        if self.server_url:
            try:
                with measure("skills.classify_client"):
                    classified = client.skill_classify(self.server_url, text)
            except Exception:
                logger.exception("skill_classify failed; falling through")
                classified = {"name": "none"}
            name = classified.get("name", "none")
            if name and name != "none":
                skill = self._skills.get(name)
                if skill is not None:
                    logger.info("skill classified: %s", name)
                    return self._build_skill_intent(skill, text), "skill"
                logger.warning(
                    "gemma picked skill %r but registry doesn't have it; "
                    "falling through to /intent_fast", name,
                )

        # Layer 3: legacy /intent_fast → /intent
        if self.server_url:
            return client.intent_fast(self.server_url, text), "server"

        return self._classify_intent_local(text), "local"

    def _build_skill_intent(self, skill, text: str) -> dict:
        """Wrap a gemma-classified skill into the same shape as legacy
        intent dicts so process_command can route uniformly. The returned
        dict carries `intent: 'skill'` and a nested `skill_match` —
        process_command checks this and dispatches via
        `_dispatch_trigger` (the same path used by mid-flight matches)
        instead of HANDLERS.

        Body extraction: try each of the skill's regex-compiled triggers
        for prefix stripping (best-effort). If none match (gemma matched
        semantically, not via a known phrase), pass the full transcript
        — the skill's prompt is responsible for handling that.
        """
        pattern = None
        prefix_match = ""
        for compiled in skill.compiled_triggers:
            m = compiled.match(text)
            if m is not None:
                pattern = compiled
                prefix_match = m.group(0)
                break
        return {
            "intent": "skill",
            "english": text,
            "params": {},
            "skill_match": TriggerMatch(
                profile=skill.capture,
                payload={
                    "skill_name": skill.name,
                    "dispatch": dict(skill.dispatch),
                    "permissions": list(skill.permissions),
                    "pattern": pattern,
                    "prefix_match": prefix_match,
                    "body": skill.body,
                    "backend": skill.backend,
                },
            ),
        }

    def _classify_intent(self, text: str) -> dict:
        """Backwards-compat wrapper used by external callers. Drops the path."""
        data, _ = self._classify_intent_with_path(text)
        return data

    def _classify_intent_local(self, text: str) -> dict:

        # Local fallback — go through the LLMInference wrapper so the backend
        # dispatcher (local/remote) is honoured. Uses the same date-in-user-message
        # convention as server.py /intent so the system prompt stays cacheable
        # for KV-cache-aware backends.
        from localai.cli_intent import INTENT_SYSTEM_PROMPT, _parse_json

        if not self.llm.is_loaded:
            raise RuntimeError("LLM not loaded — needed for intent classification")
        now = datetime.now().astimezone()
        date_context = (
            f"[Context — current date/time for relative expressions: {now.isoformat()}]\n\n"
        )
        raw = self.llm.generate(
            prompt=date_context + text,
            system_prompt=INTENT_SYSTEM_PROMPT,
            max_tokens=400,
            temperature=0.0,
        )
        try:
            data = _parse_json(raw)
        except ValueError:
            data = {"intent": "unknown", "english": text, "params": {}}
        data.setdefault("intent", "unknown")
        data.setdefault("english", text)
        data.setdefault("params", {})
        return data

    @property
    def is_ready(self) -> bool:
        return self._loading_complete.is_set()
