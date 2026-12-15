"""Wake-word voice dispatch pipeline.

When `LOCALAI_SERVER` is set, STT and LLM (used for intent classification)
are routed through that HTTP server instead of loading models in-process —
so the menu-bar app and the server can share one set of weights instead of
duplicating them in RAM/VRAM. The shim classes mirror the in-process
interfaces (`SpeechToText`, `LLMInference`) so the pipeline code itself
doesn't branch.
"""

from __future__ import annotations

import contextlib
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
# Everything else (translate, rephrase, summarize-clipboard, fix-grammar,
# explain-error, voice-note, future skills) goes through the gemma `choice`
# classifier post-STT. Adding a new skill = one SKILL.md, no regex.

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

    Misfires (e.g. "Otwórz drzwi") are tolerated — the dispatcher's
    LLM-over-installed-apps selection answers NONE for non-apps and the
    remaining fallbacks reject them with a user notification, same way it
    would handle a Whisper typo today."""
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


from localai import client
from localai.client import get_server_url
from localai.config import AppConfig, ModelConfig
from localai.datalog import DataLoggerProtocol, NullLogger
from localai.llm import LLMInference
from localai.registers import (
    ExecContext,
    RegisterError,
    RegisterFile,
    execute as execute_register_op,
    parse_register_command,
)
from localai.skills import Skill, SkillRegistry, vault_skill_dirs
from localai.stt import SpeechToText
from localai.timing import Phases, measure
from localai.wake_listener import TriggerMatch

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], None]

# How many spoken commands may be in flight at once.
#
# It used to be one, by way of a lock held across the whole of
# process_command — STT, classification and dispatch together. That
# serialised commands that contend for nothing: "Run Whatsapp" (488ms of
# STT, a regex classification costing 0ms, and 185ms of osascript) once
# waited 29.5 seconds behind an explain-snippet, having shared no resource
# with it at all.
#
# Four rather than unbounded: a person speaks a handful of commands at
# once at most, and an unbounded count would let a burst open more
# concurrent generations than the inference server will schedule anyway.
MAX_CONCURRENT_COMMANDS = 4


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


# ─── Register-machine side-effect callables ──────────────────────────────
#
# Injected into registers.ExecContext so the executor stays free of
# subprocess/Quartz dependencies (and therefore trivially testable).


def _pbpaste() -> str:
    cp = subprocess.run(
        ["pbpaste"], capture_output=True, text=True, timeout=2.0, check=False,
    )
    return cp.stdout or ""


def _pbcopy(text: str) -> None:
    subprocess.run(["pbcopy"], input=text, text=True, timeout=2.0, check=False)


def _paste_clipboard() -> None:
    from localai.textinsert import paste_clipboard

    paste_clipboard()


def _paste_at_cursor(text: str) -> None:
    # Quartz import is deferred: textinsert needs PyObjC, which the server
    # process doesn't have (and OUT-paste only makes sense in the menu app).
    from localai.textinsert import insert_text

    insert_text(text)


# ─── Skill-payload helpers ────────────────────────────────────────────────


def _payload_from_skill(
    skill: Skill,
    pattern: re.Pattern[str] | None,
    prefix_match: str,
) -> dict:
    """Build the TriggerMatch payload from a matched Skill. Both the
    mid-flight early-detection path (`match_trigger`) and the post-STT
    gemma-classified path (`_build_skill_intent`) funnel through here
    so they hand the dispatcher the same shape — including the Phase 2
    shell-class fields (`bundle_dir`, `sandbox`, `requires`)."""
    return {
        "skill_name": skill.name,
        "dispatch": dict(skill.dispatch),
        "permissions": list(skill.permissions),
        "pattern": pattern,
        "prefix_match": prefix_match,
        "body": skill.body,
        "backend": skill.backend,
        # Phase 2 shell-class extras. Populated for every skill; only
        # _handle_subprocess_skill reads them.
        "bundle_dir": skill.bundle_dir,
        "sandbox": dict(skill.sandbox),
        "requires": dict(skill.requires),
    }


# Cheap URL extractor for `inputs: [url]` shell skills. Tries the
# transcript first, then clipboard — picks the first http(s) hit.
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _substitute_template(template: str, context: dict[str, str], env: dict[str, str]) -> str:
    """Substitute `{name}` placeholders from `context` and `${VAR}` /
    `${VAR:-default}` placeholders from `env` (allowlisted). Substitution
    is done in Python with no shell involvement — `${PWD}` is NOT expanded
    by the shell, only by this function with the allowlisted env dict.

    Unknown placeholders are left in place so a missing input shows up in
    the subprocess's args rather than silently expanding to empty (which
    can break URLs / file paths in surprising ways)."""
    import os
    out = template
    for key, value in context.items():
        out = out.replace("{" + key + "}", value)
    # ${VAR:-default} → env[VAR] or default
    out = re.sub(
        r"\$\{(\w+):-([^}]*)\}",
        lambda m: env.get(m.group(1), os.environ.get(m.group(1), m.group(2))),
        out,
    )
    # ${VAR} → env[VAR] (allowlisted) or os.environ[VAR] as fallback
    out = re.sub(
        r"\$\{(\w+)\}",
        lambda m: env.get(m.group(1), os.environ.get(m.group(1), m.group(0))),
        out,
    )
    return out


def _compose_sandbox_path() -> str:
    """Build the PATH env var for kind:shell/python subprocesses per spec
    §5.4.3. LOCALAI_TOOL_DIR/bin first (isolated installs win over user-
    installed versions of the same tool), then minimal system paths.

    For Phase 2 (no sandbox enforcement) we also append /opt/homebrew/bin
    and /usr/local/bin so unstaged tools (brew installs, manual tools)
    still resolve. Phase 3 will tighten this based on each skill's
    declared install kinds."""
    import os
    tool_dir = os.environ.get("LOCALAI_TOOL_DIR", os.path.expanduser("~/.localai/tools"))
    parts = [
        f"{tool_dir}/bin",
        "/opt/homebrew/bin",  # Apple Silicon brew
        "/usr/local/bin",     # Intel brew / /usr/local
        "/usr/bin",
        "/bin",
    ]
    return ":".join(parts)


# ─── Pipeline ─────────────────────────────────────────────────────────────


class Pipeline:
    """STT → intent classification → dispatch on a pre-recorded audio buffer.

    Audio capture lives in `WakeListener`; this class only handles what
    happens after a complete utterance is in hand.
    """

    def __init__(
        self, config: AppConfig, data_logger: DataLoggerProtocol | None = None,
        skills: SkillRegistry | None = None,
        registers: RegisterFile | None = None,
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
        # Serialises *in-process* model use only. In server mode `stt` and
        # `llm` are stateless HTTP shims and there is nothing here to
        # protect, so this is not taken at all.
        self._model_lock = threading.Lock()
        # The register machine is the one piece of shared mutable state a
        # dispatch touches: `_register_last`, and the read-modify-write of
        # an APL over the register file.
        self._register_lock = threading.Lock()
        # Admission, not mutual exclusion — see MAX_CONCURRENT_COMMANDS.
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT_COMMANDS)
        self._loading_complete = threading.Event()
        self._datalog = data_logger or NullLogger()
        # Skill registry — owns the trigger table and the file watcher.
        # Caller can inject a pre-built one for tests; the default loads
        # from the package's skills_builtin/ + ~/.config/localai/skills/.
        self._skills = skills if skills is not None else SkillRegistry(
            vault_dirs=vault_skill_dirs()
        )
        # Prompt-register machine (docs/registers.md). The menu app reads
        # `.registers` to render the HUD submenu and subscribes to its
        # on_change callback. watch=True: the server's /registers web
        # console mutates the same JSON file — the watcher picks those
        # changes up so the HUD stays live (~2s poll, same as skills).
        self.registers = registers if registers is not None else RegisterFile(watch=True)
        # %last pseudo-register — result of the previous APL. Transient by
        # design (not persisted): "the last result" shouldn't outlive the
        # session that produced it.
        self._register_last = ""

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
        """Mid-flight regex match against every loaded skill's triggers.
        Sub-millisecond check on the prefix-STT result — runs while audio
        is still being captured, so a hit can swap the capture profile
        before the default silence detector truncates long-form speech.

        Any skill whose `triggers:` match wins here: dictation gets
        lenient capture (silence 4s, max 180s) so the user can pause
        while dictating; voice-note gets the same so "zanotuj że…"
        survives think-pauses; future long-form skills inherit this
        for free by declaring their triggers + capture profile.

        Skills with no trigger match still get classified post-STT by
        the gemma `choice` classifier — semantic match, no regex needed.
        Returns None when nothing matches; the caller (WakeListener)
        keeps the default profile and lets post-STT classification take
        over.
        """
        match = self._skills.match(prefix_text)
        if match is None:
            return None
        skill = match.skill
        return TriggerMatch(
            profile=skill.capture,
            payload=_payload_from_skill(skill, match.pattern, match.prefix_match),
        )

    def skill_match(self, name: str, paste: bool = False) -> TriggerMatch | None:
        """The TriggerMatch a spoken trigger would have produced for skill
        `name`, without one having been spoken — for a push button that
        already says what the capture is. No pattern, so the dispatcher
        keeps the whole transcript as the body rather than stripping a
        prefix nobody said. None if the skill is unknown or inactive.

        `paste` asks a dictation to land at the cursor rather than only on
        the clipboard — what a button wants, since the hand that pressed
        it is already where the text should go."""
        skill = self._skills.get(name)
        if skill is None or not skill.is_active:
            return None
        payload = _payload_from_skill(skill, None, "")
        payload["paste"] = paste
        return TriggerMatch(profile=skill.capture, payload=payload)

    def wants_selection_snapshot(self) -> bool:
        """True when any active kind:llm skill declares `selection` in its
        inputs. Gates the selection tier of the wake-time context snapshot —
        the synth-⌘C fallback is intrusive enough that we only run it when
        some loaded skill can actually consume the result. Evaluated per
        wake (registry hot-reloads)."""
        try:
            for name in self._skills.names():
                s = self._skills.get(name)
                if (
                    s is not None and s.is_active and s.kind == "llm"
                    and "selection" in (s.dispatch.get("inputs") or [])
                ):
                    return True
        except Exception:
            logger.exception("wants_selection_snapshot check failed")
        return False

    def wants_frontmost_snapshot(self) -> bool:
        """True when any active kind:llm skill declares `frontmost` in its
        inputs. Gates the frontmost tier of the wake-time context snapshot —
        frontmost is the most volatile input (a cmd-tab during STT/classify
        changes it), so freezing it at wake keeps the "what you had when
        you summoned the assistant" rule. Evaluated per wake."""
        try:
            for name in self._skills.names():
                s = self._skills.get(name)
                if (
                    s is not None and s.is_active and s.kind == "llm"
                    and "frontmost" in (s.dispatch.get("inputs") or [])
                ):
                    return True
        except Exception:
            logger.exception("wants_frontmost_snapshot check failed")
        return False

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

    def _model_guard(self):
        """Hold the model lock only when there is an in-process model to
        protect. Whisper and llama-cpp are not thread-safe; the HTTP shims
        that replace them in server mode are stateless."""
        return self._model_lock if not self.server_url else contextlib.nullcontext()

    def process_command(
        self,
        audio: np.ndarray,
        on_status: StatusCallback | None = None,
        uid: int = -1,
        match: TriggerMatch | None = None,
        snapshot: dict | None = None,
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

        `snapshot` is the wake-time clipboard/selection dict captured by
        WakeListener (selection.ContextSnapshot). LLM skills read their
        clipboard/selection inputs from it instead of live — so copying
        something new while an earlier command is still in STT/classify
        can't contaminate that command. None (ad-hoc callers) = live reads.
        """
        with self._slots:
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
                with phases.step("stt"), self._model_guard():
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
                self._dispatch_trigger(text, match, uid, on_status, phases, snapshot)
                return

            if on_status:
                on_status("Classifying...")

            intent_t0 = time.monotonic()
            try:
                with phases.step("intent"), self._model_guard():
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
                    snapshot,
                )
                return

            # ─── Register-machine opcode ────────────────────────────────
            # Layer 1.5 parsed the utterance into a RegisterOp (or a
            # recognized-but-invalid command). Deterministic ops run
            # sub-ms; APL goes through /llm.
            if intent_name == "register":
                self._dispatch_register(intent_data, uid, on_status, phases)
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
        snapshot: dict | None = None,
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
                    if payload.get("paste"):
                        # Push-button dictation: type it where the cursor
                        # is. The text stays on the clipboard too, so a
                        # paste that landed nowhere costs one ⌘V, not the
                        # dictation.
                        _paste_clipboard()
                        result = f"pasted {len(body)} chars at cursor"
                    else:
                        result = f"copied {len(body)} chars to clipboard"
                        _notify(f"LocalAI: {skill_name}", body[:80])
                elif kind == "llm":
                    result, spoke = self._handle_llm_skill(
                        skill_name=skill_name,
                        dispatch_spec=dispatch_spec,
                        backend=payload.get("backend"),
                        prompt_template=payload.get("body", "") or "",
                        transcript_body=body,
                        snapshot=snapshot,
                    )
                    # _handle_llm_skill routes the response to its declared
                    # output sinks (clipboard / notification / speak) and
                    # returns (status_for_log, spoke_flag).
                elif kind in ("shell", "python"):
                    result = self._handle_subprocess_skill(
                        kind=kind,
                        skill_name=skill_name,
                        dispatch_spec=dispatch_spec,
                        bundle_dir=payload.get("bundle_dir"),
                        sandbox=payload.get("sandbox") or {},
                        requires=payload.get("requires") or {},
                        transcript_body=body,
                    )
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

    def _dispatch_register(
        self,
        intent_data: dict,
        uid: int,
        on_status: StatusCallback | None,
        phases: Phases,
    ) -> None:
        """Execute one register-machine opcode (docs/registers.md).

        Deterministic ops (MOV/SWP/CAT/STO/CLR/OUT/SHOW) touch only the
        register file and the clipboard. APL renders the code register as
        a prompt and calls /llm — same server path as kind:llm skills.
        Every op lands in events.jsonl as `register:<OPCODE>`.

        Serialised against other register ops, and only against those.
        This is the one dispatch that touches shared mutable pipeline
        state — `_register_last`, and the read-modify-write an APL performs
        over the register file — and it is why the old whole-command lock
        existed. Nothing else needs it.
        """
        with self._register_lock:
            from localai.cli_dispatch import _notify

            op = intent_data.get("register_op")
            intent_label = f"register:{op.op}" if op is not None else "register:ERR"
            dispatch_t0 = time.monotonic()

            error = intent_data.get("register_error")
            if error or op is None:
                error = error or "nierozpoznana komenda rejestrów"
                _notify("LocalAI: rejestry", error)
                phases.finish()
                self._datalog.dispatch(
                    uid=uid, intent=intent_label, ok=False, result=error,
                    duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                )
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: register")
                return

            if on_status:
                on_status(f"Register {op.op}...")

            ctx = ExecContext(
                clipboard_read=_pbpaste,
                clipboard_write=_pbcopy,
                paste=_paste_at_cursor,
                llm=self._register_llm,
                skill_body=self._skill_body,
                last=self._register_last,
            )
            try:
                with phases.step("dispatch", intent=intent_label):
                    status = execute_register_op(op, self.registers, ctx)
            except RegisterError as exc:
                _notify("LocalAI: rejestry", str(exc))
                phases.finish()
                self._datalog.dispatch(
                    uid=uid, intent=intent_label, ok=False, result=str(exc),
                    duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                )
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: register")
                return
            except Exception as exc:
                logger.exception("Register dispatch failed")
                _notify("LocalAI: action failed", str(exc))
                phases.finish()
                self._datalog.dispatch(
                    uid=uid, intent=intent_label, ok=False, result=str(exc),
                    duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
                )
                _play_sound_async(self.config.feedback.sound_error)
                if on_status:
                    on_status("Error: register")
                return

            self._register_last = ctx.last
            _notify("LocalAI: rejestry", status[:200])
            self._datalog.dispatch(
                uid=uid, intent=intent_label, ok=True, result=status,
                duration_ms=(time.monotonic() - dispatch_t0) * 1000.0,
            )
            phases.finish()
            _play_sound_async(self.config.feedback.sound_done)
            if on_status:
                on_status(f"Done: {op.op}")

    def _register_llm(self, prompt: str) -> str:
        """LLM callable for APL. Server mode only — same constraint as
        kind:llm skills (the menu app never loads a 32B in-process)."""
        if not self.server_url:
            raise RegisterError("APL wymaga trybu serwera (LOCALAI_SERVER)")
        return client.llm(
            self.server_url,
            prompt=prompt,
            system=None,
            max_tokens=2000,
            temperature=0.0,
        )

    def _skill_body(self, name: str) -> str | None:
        """@name fallback for register reads: named library misses resolve
        against the skill registry, so `APL @translate …` reuses SKILL.md
        prompt bodies directly. Restricted to kind:llm — only those bodies
        are prompts; note/dictation/shell bodies are docs."""
        skill = self._skills.get(name)
        if skill is None or skill.kind != "llm":
            return None
        return skill.body

    def _handle_subprocess_skill(
        self,
        *,
        kind: str,                  # "shell" or "python"
        skill_name: str,
        dispatch_spec: dict,
        bundle_dir: Path | None,
        sandbox: dict,
        requires: dict,
        transcript_body: str,
    ) -> str:
        """Execute a kind:shell or kind:python skill.

        kind: shell  — runs `dispatch.command` after `{name}` substitution
                       from declared `inputs` and `${VAR}` substitution from
                       allowlisted env vars. Parsed with `shlex.split` and
                       executed with `shell=False`.
        kind: python — runs `dispatch.script` (relative to bundle/scripts/)
                       via the harness's Python interpreter, with the same
                       substitution applied to optional `dispatch.args`.

        Phase 2 policy: **no sandbox enforcement**. Logs a [WARN] line and
        a one-time UI notification so the user sees what's happening.
        Phase 3 will refuse to run without a sandbox: block.

        Returns a one-line status string for the dispatch log."""
        from localai.cli_dispatch import _notify

        if bundle_dir is None:
            raise RuntimeError(
                f"skill {skill_name!r} kind={kind!r} requires a bundle_dir "
                "(set by SkillRegistry); legacy flat skills don't support "
                "shell-class kinds — migrate to <name>/SKILL.md layout"
            )

        if not sandbox:
            logger.warning(
                "[WARN] skill %r kind=%s running UNSANDBOXED — sandbox "
                "enforcement lands in Phase 3 (see docs/SKILL_MD_SPEC.md §5.5)",
                skill_name, kind,
            )
            _notify(
                f"LocalAI: {skill_name} (unsandboxed)",
                "kind:shell/python skill ran without sandbox. Phase 3 will require sandbox config.",
            )

        # ── Build the inputs context (template substitution) ────────────
        inputs_spec = list(dispatch_spec.get("inputs", []) or [])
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
            from localai.selection import read_frontmost
            try:
                context["frontmost"] = read_frontmost()
            except Exception:
                logger.exception("frontmost lookup failed for skill %s", skill_name)
                context["frontmost"] = ""
        if "url" in inputs_spec:
            # Look in transcript first (the user said it), then clipboard.
            url_match = _URL_RE.search(transcript_body)
            if url_match is None and "clipboard" in context:
                url_match = _URL_RE.search(context["clipboard"])
            if url_match is None:
                # Last-ditch: try clipboard even if not declared as input.
                try:
                    cp = subprocess.run(
                        ["pbpaste"], capture_output=True, text=True,
                        timeout=2.0, check=False,
                    )
                    url_match = _URL_RE.search(cp.stdout or "")
                except Exception:
                    url_match = None
            if url_match is None:
                _notify(
                    f"LocalAI: {skill_name}",
                    "No URL in voice or clipboard.",
                )
                return f"no URL provided for shell skill {skill_name!r}"
            context["url"] = url_match.group(0).rstrip(".,;:!?\"')")

        # ── Build the env passed to the subprocess (allowlist) ──────────
        # Always-allowed: HOME (so ~ expansion works), PATH (we set it),
        # and tool-dir / output-dir conventions. Anything in requires.env
        # is forwarded if set in the harness env.
        import os
        subprocess_env = {
            "HOME": os.environ.get("HOME", ""),
            "PATH": _compose_sandbox_path(),
            "LOCALAI_TOOL_DIR": os.environ.get(
                "LOCALAI_TOOL_DIR", os.path.expanduser("~/.localai/tools")
            ),
        }
        # `dispatch.outbox` hands a script the folder itself, for files it
        # writes on its own (binary, several at once). `output: outbox`
        # is the other way in: the harness saves stdout there.
        from localai import outbox
        box = None
        if dispatch_spec.get("outbox") or outbox.writes_outbox(dispatch_spec):
            box = outbox.resolve(self.config.outboxes, dispatch_spec)
            subprocess_env["LOCALAI_OUTBOX"] = str(box.resolved_path)
        for env_var in (requires.get("env") or []):
            val = os.environ.get(str(env_var))
            if val:
                subprocess_env[str(env_var)] = val
        # Substitution dict for ${VAR} expansion in the command template.
        env_for_template = dict(subprocess_env)
        env_for_template["SKILL_NAME"] = skill_name

        # ── Compose argv ────────────────────────────────────────────────
        if kind == "shell":
            command_template = dispatch_spec.get("command")
            if not isinstance(command_template, str) or not command_template.strip():
                raise RuntimeError(
                    f"skill {skill_name!r} kind=shell missing dispatch.command (a template string)"
                )
            command_str = _substitute_template(command_template, context, env_for_template)
            # shell=False with shlex.split: defeats the most common
            # injection vectors (no command chaining, no env expansion
            # by the shell). The template substitution already happened
            # in Python with explicit context+env allowlists.
            import shlex
            argv = shlex.split(command_str)
        else:
            script_rel = dispatch_spec.get("script")
            if not isinstance(script_rel, str) or not script_rel.strip():
                raise RuntimeError(
                    f"skill {skill_name!r} kind=python missing dispatch.script (relative path under scripts/)"
                )
            script_path = bundle_dir / "scripts" / script_rel
            if not script_path.exists():
                raise RuntimeError(
                    f"skill {skill_name!r} script not found: {script_path}"
                )
            import sys
            argv = [sys.executable, str(script_path)]
            for arg_tpl in (dispatch_spec.get("args") or []):
                argv.append(_substitute_template(str(arg_tpl), context, env_for_template))

        # ── Execute ─────────────────────────────────────────────────────
        timeout = float(sandbox.get("timeout_s", 60))
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=subprocess_env,
                check=False,
                # cwd is the bundle dir so relative paths in scripts/ resolve.
                cwd=str(bundle_dir),
            )
        except subprocess.TimeoutExpired:
            _notify(f"LocalAI: {skill_name}", f"timeout after {timeout:.0f}s")
            return f"timeout after {timeout:.0f}s"

        # ── Route output ────────────────────────────────────────────────
        output_spec = str(dispatch_spec.get("output", "notification") or "notification")
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        if proc.returncode != 0:
            # Prefer stdout (the script's user-facing error message) over
            # stderr (typically diagnostic logs that may have fired BEFORE
            # the actual failure). Falls back to stderr only when the
            # script printed nothing to stdout. Symmetric with the success
            # path below, which also routes stdout.
            msg = stdout or stderr or f"exit {proc.returncode}"
            _notify(f"LocalAI: {skill_name} failed", msg[:200])
            return f"exit {proc.returncode}: {msg[:80]}"

        # Success: route stdout. Empty stdout is OK — many shell skills
        # have side-effects (write files, send messages) with no body.
        ui_text = stdout or "(no output)"
        if "clipboard" in output_spec and stdout:
            try:
                subprocess.run(["pbcopy"], input=stdout, text=True, check=False)
            except Exception:
                logger.exception("pbcopy failed for skill %s", skill_name)
        if "notification" in output_spec:
            _notify(f"LocalAI: {skill_name}", ui_text[:200])
        if box is not None and outbox.writes_outbox(dispatch_spec):
            sent = outbox.deliver(
                box, outbox.filename_for(dispatch_spec, stdout, fallback=skill_name), stdout)
            _notify(f"LocalAI: {skill_name} → outbox", f"{box.label}: {sent.name}")

        return f"ok ({len(stdout)} chars stdout)"

    def _handle_llm_skill(
        self,
        *,
        skill_name: str,
        dispatch_spec: dict,
        backend: str | None,
        prompt_template: str,
        transcript_body: str,
        snapshot: dict | None = None,
    ) -> tuple[str, bool]:
        """Execute an LLM-driven skill: collect declared inputs, render
        the prompt template, call the LLM, route the response to the
        configured output sinks. Returns `(status, spoke)` where `status`
        is a one-line summary for the dispatch log and `spoke` is True
        when the skill dispatched audio output via /tts (caller uses
        this to suppress the success-cue sound, since the spoken response
        is itself the indicator).

        `snapshot`, when present, is the wake-time clipboard/selection
        capture (see selection.py) — preferred over live reads so long
        STT/classify phases can't pick up a clipboard the user changed
        after speaking.

        Inputs available via `inputs:` in skill frontmatter:
          - `transcript`  — the user's words after the trigger prefix
          - `clipboard`   — pbpaste content (wake-time snapshot if available)
          - `selection`   — selected text at wake time (AX / synth ⌘C,
                            see selection.py); falls back to clipboard
                            when empty or unavailable, so the skill
                            always has *something* to work on
          - `frontmost`   — frontmost app + front window title
                            ("App — Title"; wake-time snapshot when
                            available, see selection.read_frontmost)
        Output sinks via `output:` (combine with `+`):
          - `clipboard`     — pbcopy the response
          - `notification`  — show response in macOS notification (≤200 chars)
          - `speak`         — synthesize via Piper (server /tts) and play
          - `inbox`         — queue in the server-side inbox (review later
                              at /inbox; for background skills that must
                              not interrupt reading)
          - `outbox`        — write a file into the folder labelled
                              `dispatch.outbox` (see outbox.py)
          - (extensible: append-to-vault — TODO)
        """
        from localai import outbox
        from localai.cli_dispatch import _notify

        inputs_spec = list(dispatch_spec.get("inputs", []) or [])
        output_spec = str(dispatch_spec.get("output", "notification") or "notification")

        # Before the LLM call: a bad label raises here and costs nothing.
        box = (outbox.resolve(self.config.outboxes, dispatch_spec)
               if outbox.writes_outbox(dispatch_spec) else None)

        # Collect inputs declared by the skill. Only the requested ones
        # are populated — saves a pbpaste / osascript call when the skill
        # doesn't need that context. Wake-time snapshot wins over live
        # reads; live reads remain the fallback for ad-hoc callers (CLI)
        # that have no snapshot.
        snap = snapshot or {}
        context: dict[str, str] = {"transcript": transcript_body}
        if "clipboard" in inputs_spec or "selection" in inputs_spec:
            if "clipboard" in snap:
                context["clipboard"] = snap["clipboard"]
            else:
                try:
                    cp = subprocess.run(
                        ["pbpaste"], capture_output=True, text=True,
                        timeout=2.0, check=False,
                    )
                    context["clipboard"] = cp.stdout or ""
                except Exception:
                    logger.exception("pbpaste failed for skill %s", skill_name)
                    context["clipboard"] = ""
        if "selection" in inputs_spec:
            sel = snap.get("selection")
            if sel is None:
                from localai.selection import read_selection
                try:
                    sel = read_selection()
                except Exception:
                    logger.exception("selection read failed for skill %s", skill_name)
                    sel = ""
            # Empty selection → clipboard, so "copy → speak" keeps working
            # for users without the Accessibility grant.
            context["selection"] = sel or context.get("clipboard", "")
        if "frontmost" in inputs_spec:
            fm = snap.get("frontmost")
            if fm is None:
                from localai.selection import read_frontmost
                try:
                    fm = read_frontmost()
                except Exception:
                    logger.exception("frontmost lookup failed for skill %s", skill_name)
                    fm = ""
            context["frontmost"] = fm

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
        # What the skill actually worked on — selection when it had one,
        # clipboard otherwise. Feeds the inbox `snippet` field and the
        # empty-result diagnostics.
        source_snippet = context.get("selection") or context.get("clipboard", "")

        inbox_note = ""
        if "inbox" in output_spec and (not response or response.strip() in ("[]", "{}")):
            # Empty result — usually a stale/partial clipboard (the skill
            # prompts return [] when there's nothing to work with). Don't
            # queue noise; instead tell the user what the model actually
            # saw so they can re-copy and retry.
            snip = source_snippet.strip()
            inbox_note = (
                f"pusty wynik — w schowku było: „{snip[:60]}”" if snip
                else "pusty wynik — schowek był pusty"
            )
        elif "inbox" in output_spec:
            # Queue in the server-side inbox. The clipboard snapshot taken
            # above is the "source snippet" — what the user had selected
            # when they spoke. On failure fall back to pbcopy so a slow
            # LLM answer is never silently lost.
            try:
                client.inbox_add(
                    self.server_url,
                    skill=skill_name,
                    snippet=source_snippet,
                    transcript=transcript_body,
                    response=response,
                )
                inbox_note = "w inboxie ✓"
            except Exception:
                logger.exception("inbox_add failed for skill %s", skill_name)
                try:
                    subprocess.run(
                        ["pbcopy"], input=response, text=True,
                        timeout=2.0, check=False,
                    )
                except Exception:
                    logger.exception("fallback pbcopy failed for skill %s", skill_name)
                inbox_note = "inbox niedostępny — wynik w schowku"
        if "notification" in output_spec or output_spec == "notification":
            preview = response[:200]
            _notify(f"LocalAI: {skill_name}", preview)
        elif "inbox" in output_spec:
            # Inbox sinks stay quiet by design — just a short "queued"
            # confirmation so the user can keep reading.
            _notify(f"LocalAI: {skill_name}", inbox_note)
        elif output_spec == "clipboard":
            # Clipboard-only: still flash a brief notification with a tiny
            # preview so the user knows it's done.
            _notify(f"LocalAI: {skill_name}", response[:80])

        # Last of the visible sinks, because a failed delivery raises: the
        # caller turns that into the error sound and notification, and the
        # response goes to the clipboard so the LLM call is not wasted.
        if box is not None:
            try:
                sent = outbox.deliver(
                    box, outbox.filename_for(dispatch_spec, response, fallback=skill_name),
                    response)
            except outbox.OutboxError as exc:
                if not response:
                    raise
                _pbcopy(response)
                raise outbox.OutboxError(f"{exc} — wynik w schowku") from exc
            _notify(f"LocalAI: {skill_name} → outbox", f"{box.label}: {sent.name}")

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

        # Layer 1.5: prompt-register machine (docs/registers.md). Closed
        # grammar, regex-parsed — sub-ms like open_app. A recognized
        # command with a bad operand (register index out of range) still
        # short-circuits here: the user clearly addressed the register
        # machine, so surface the error instead of letting gemma guess.
        try:
            reg_op = parse_register_command(text)
        except RegisterError as exc:
            logger.info("register command with bad operand: %s", exc)
            return {
                "intent": "register", "english": text, "params": {},
                "register_error": str(exc),
            }, "shortcut"
        if reg_op is not None:
            logger.info("intent shortcut: register %s", reg_op.describe())
            return {
                "intent": "register", "english": reg_op.describe(), "params": {},
                "register_op": reg_op,
            }, "shortcut"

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
                payload=_payload_from_skill(skill, pattern, prefix_match),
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
