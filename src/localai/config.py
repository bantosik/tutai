"""Configuration management for LocalAI."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class ModelConfig:
    whisper_model: str = "base"
    whisper_language: str | None = None  # None = auto-detect
    # Backend for Whisper: "faster" (faster-whisper, CPU int8) or "mlx"
    # (mlx-whisper, Apple Silicon Metal/ANE). Default keeps existing behaviour.
    whisper_backend: str = "faster"
    # Backend for LLM: "local" (llama-cpp-python, GGUF + Metal) or "remote"
    # (HTTP delegation to an OpenAI-compatible server — current project
    # default points at llama.cpp's `llama-server` on :8080 with
    # `--cache-reuse 256`; oMLX is an alternative). Remote unlocks KV-cache
    # reuse across requests, which is a big win for /intent where the same
    # long system prompt is sent every time.
    llm_backend: str = "local"
    llm_model: str = ""
    llm_n_gpu_layers: int = -1  # -1 = offload all layers to Metal
    llm_context_length: int = 4096
    # Remote-backend overrides. Empty values trigger env-var lookup
    # (LOCALAI_LLM_URL / _API_KEY / _MODEL), then auto-discovery of a local
    # oMLX install via `~/.omlx/settings.json` as a fallback. Set explicitly
    # here when pointing at llama-server, vLLM, or a remote machine.
    llm_remote_url: str = ""
    llm_remote_api_key: str = ""
    llm_remote_model: str = ""
    # Small model used by /intent_fast for simple-intent classification +
    # structured-output param extraction. Resolved against the same remote
    # URL/API key as `llm_remote_model`. Empty = no fast path; everything
    # routes through the slower 32B /intent.
    llm_intent_fast_model: str = ""
    # open_app's embedding head (see app_select.py): a directory with
    # onnx/model.onnx, or a Hugging Face repo id found in the HF cache.
    # Absent or "" = gemma alone. The threshold is the head's probability
    # below which a spoken name goes to gemma instead.
    app_select_embedder: str = "BAAI/bge-m3"
    app_select_threshold: float = 0.3
    # Anthropic Messages API — opt-in cloud backend for skills marked
    # `backend: haiku` in their frontmatter. Key resolution:
    # LOCALAI_ANTHROPIC_KEY env > ANTHROPIC_API_KEY env > this field.
    # Default model id used when a skill's `backend:` resolves to "haiku".
    # Stored as plain text in config — for LaunchAgent production, prefer
    # the env-var path via the plist EnvironmentVariables block.
    anthropic_api_key: str = ""
    llm_haiku_model: str = "claude-haiku-4-5"
    tts_model: str = ""
    tts_config: str = ""


@dataclass
class AudioConfig:
    sample_rate: int = 16000
    channels: int = 1
    vad_threshold: float = 0.5
    silence_duration: float = 1.5  # seconds of silence to auto-stop
    max_duration: float = 30.0


@dataclass
class WakeConfig:
    """Always-on wake-word listener settings."""

    word: str = "hey_jarvis"
    # 0.3 is permissive — openWakeWord's pre-trained models score lower for
    # non-American-English pronunciation, so the published 0.5 cuts off
    # legitimate fires. Raise toward 0.5+ if you hit false triggers.
    threshold: float = 0.3
    # End the command capture after this much continuous silence (post-voice).
    # Trade-off: lower = snappier finalize, but mid-sentence stutters/breaths
    # truncate the utterance. 1.2s tolerates natural pauses without making
    # short commands feel laggy.
    silence_duration: float = 1.2
    # Hard cap on a single command capture, regardless of VAD. Acts as a
    # safety net when the dictation mid-flight regex misses (e.g. Whisper
    # mishears "Dyktuj" on a 1.5s prefix as "Duktuj") — without it the
    # user gets a 12s truncated capture for what should have been a long
    # dictation. 30s is generous enough that those misses still produce
    # usable output, but tight enough that an accidental wake-fire on
    # ambient speech doesn't run for minutes.
    max_command_duration: float = 30.0


@dataclass
class ButtonsConfig:
    """Push-button capture: start a command without the wake word.

    A binding is `mouse:<n>` — the CGEvent button number, so 2 is the
    middle button, 3 the side "back" button, 4 the side "forward" one —
    or `key:f13` … `key:f20`, for a mouse whose own software can only
    send keystrokes. Empty string disables that button.

    `dictation` starts a capture already marked as the `dictation_skill`
    (its long profile from the first sample, no spoken trigger needed);
    `command` starts an ordinary one that prefix detection and the
    classifier decide, exactly as after the wake word. Pressing either
    while a capture is running stops it.

    `swallow` keeps a bound button's click from also reaching the app
    under the cursor — otherwise a side button is also Back in the
    browser. It needs the Accessibility grant LocalAI already has for
    selection; without it the tap is listen-only and says so in the log.
    """

    enabled: bool = True
    # F18/F19 by default: keys no keyboard has, so nothing else uses them,
    # and a remapper (Karabiner-Elements, clients/karabiner/) turns a
    # mouse button or a shortcut into one. Binding a side button directly
    # (`mouse:3`) also works, but swallows Back/Forward everywhere.
    dictation: str = "key:f18"
    command: str = "key:f19"
    dictation_skill: str = "dictation"
    # Paste a button dictation at the cursor (it stays on the clipboard
    # too). False = clipboard only, like a wake-word dictation.
    dictation_paste: bool = True
    # Silence that ends a button dictation; 0 = the skill's own (4s).
    # 2s was tried and cut off thinking pauses mid-dictation.
    dictation_silence_s: float = 0.0
    swallow: bool = True


@dataclass
class DataLoggingConfig:
    """Append-only data capture for future model training/fine-tuning.

    Off by default. When on, every voice-pipeline event (wake fire, command
    capture, STT, intent, dispatch) lands in `events.jsonl` and the captured
    audio is saved as a WAV under `audio/`. Stays entirely local.
    """

    enabled: bool = False
    dir: str = "~/.local/share/localai/data"
    save_audio: bool = True
    # Files older than this are pruned on app start. 0 = never prune.
    retention_days: int = 30


@dataclass
class FeedbackConfig:
    """Audio cues for pipeline state changes.

    Four events:
      - `sound_capture_start`: wake fired, capture begun. The "I heard
        you, recording now" cue.
      - `sound_capture_end`:   silence/timeout, audio captured. The "got
        it, processing now" cue.
      - `sound_done`:          dispatch finished successfully. Skills
        whose `output:` includes `speak` suppress this — their spoken
        response is itself the completion signal.
      - `sound_error`:         STT/intent/dispatch failure.
    Empty path = silent for that event.
    """

    sound_capture_start: str = "/System/Library/Sounds/Tink.aiff"
    sound_capture_end: str = "/System/Library/Sounds/Bottle.aiff"
    sound_done: str = "/System/Library/Sounds/Pop.aiff"
    sound_error: str = "/System/Library/Sounds/Basso.aiff"


def _frontmatter_description(text: str) -> str:
    """`description` from a YAML frontmatter block, or "" when there is no
    frontmatter or no such key. Never raises: a vault.md someone is
    mid-edit must degrade to its body, not take routing down."""
    if not text.lstrip().startswith("---"):
        return ""
    parts = text.split("---", 2)
    if len(parts) < 3:
        return ""
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return ""
    if not isinstance(meta, dict):
        return ""
    value = meta.get("description")
    return value.strip() if isinstance(value, str) else ""


@dataclass
class VaultConfig:
    """One notes vault the system can route memos into and write to.

    Config carries the name and the path, and nothing else that could go
    stale.

    The **description** — what belongs here, which is what a router
    matches a memo against — is preferably owned by the vault itself in
    `.localai/vault.md`, so it travels with the vault and cannot drift
    from the conventions the vault actually follows. The `description`
    field here is a fallback for a vault that has not written one yet.

    Whether writes are safe is **never** read from config: `is_git()`
    shells out and asks. A vault that gains git upgrades with no config
    edit, and a config cannot claim git for a directory that has none.
    That matters because git-or-not is what decides whether a write needs
    a human gate or only an undo affordance.
    """

    name: str
    path: str
    description: str = ""

    @property
    def resolved_path(self) -> Path:
        return Path(self.path).expanduser()

    def exists(self) -> bool:
        return self.resolved_path.is_dir()

    def is_git(self) -> bool:
        """True when the path is inside a git work tree.

        Asked, not configured, and asked of git rather than of the
        filesystem: `.git` can be a file (worktrees, submodules) and its
        presence is not the same question as "can I commit here".
        """
        import subprocess

        if not self.exists():
            return False
        try:
            cp = subprocess.run(
                ["git", "-C", str(self.resolved_path), "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, timeout=5.0, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return cp.returncode == 0 and cp.stdout.strip() == "true"

    def describe(self, max_chars: int = 1200) -> str:
        """What belongs in this vault, as a router should see it.

        The vault's own `.localai/vault.md` wins over the config field; a
        vault that has not written one falls back to config, and one with
        neither returns an empty string — which a router should treat as
        "cannot route here", not as "routes anything".

        Same split SKILL.md uses: a `description:` in YAML frontmatter is
        the classifier-facing text, and the body is for whoever writes in
        the vault. Without the split, note-naming conventions and folder
        layout end up in the routing prompt, where they are noise at best
        — and descriptions are measurably load-bearing (docs/routing-eval.md).
        A file with no frontmatter falls back to its whole text, so a
        one-paragraph vault.md still works.
        """
        own = self.resolved_path / ".localai" / "vault.md"
        try:
            text = own.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            text = _frontmatter_description(text) or text
        return (text or self.description.strip())[:max_chars]


@dataclass
class OutboxConfig:
    """A labelled folder finished files are dropped into (outbox.py).

    Skills name the `label`; the path is this machine's business."""

    label: str
    path: str

    @property
    def resolved_path(self) -> Path:
        return Path(self.path).expanduser()


@dataclass
class WorkflowsConfig:
    """Which workflows a person may start by hand, past the proposal.

    A proposal is what lets the *machine* offer an operation, and it is
    deliberately strict: nothing runs on an item it was not proposed for.
    But a classifier gets things wrong in both directions, and when it
    does, the item becomes unreachable — a memo opening with the word
    "Pomysł" that `idea-note` declined cannot be turned into an idea note
    at all.

    `manual` is the way out, and it is narrow on purpose. It relaxes the
    *proposal* only. The structural rules still hold: the item must be in
    `library`, must match the workflow's declared source and gate, and a
    workflow that writes to the inbox may still never consume an `agent`
    item — that guard is what stops a proposer feeding itself for ever,
    and no config field may switch it off.

    Empty by default: every workflow stays proposal-gated until someone
    names it here.
    """

    manual: list[str] = field(default_factory=list)


@dataclass
class ServerConfig:
    """What `localai-server` loads before the first request asks for it.

    `preload` names the components warmed at startup, in the background:
      - `whisper`      — the configured STT model (every voice command
                         needs it, so warming it only moves the wait)
      - `app_selector` — open_app's bge-m3 embedding head, 2.3GB
    Anything not named still loads, lazily, on the first request that
    needs it. Empty list = nothing is loaded until it is used.
    """

    preload: list[str] = field(default_factory=lambda: ["whisper", "app_selector"])


# Machine-size presets, selected by `profile:` at the top of config.yaml.
# A profile only supplies defaults: anything the file sets itself wins, so
# a profile can be adopted without losing a single override. A config with
# no `profile:` key gets neither preset — exactly the behaviour from before
# profiles existed, so an existing install changes nothing until it opts in.
#
# Resident memory, roughly (weights + runtime; oMLX's KV cache on top):
#   small — gemma-4-e4b 4bit for every local LLM call (~4GB in oMLX),
#           Whisper large-v3-turbo (~1.6GB), no embedding head. ~7GB in all.
#           Fits a 16GB Mac with room for a browser.
#   large — Qwen2.5-32B 4bit (~18GB) + gemma (~4GB) in oMLX, Whisper
#           turbo, bge-m3 head (2.3GB) warmed at start. ~27GB in all;
#           wants 36GB or more.
PROFILES: dict[str, dict] = {
    "small": {
        "models": {
            "whisper_backend": "mlx",
            "whisper_model": "mlx-community/whisper-large-v3-turbo",
            "llm_backend": "remote",
            # One model in oMLX instead of two: the "full" route and the
            # fast route are the same gemma.
            "llm_remote_model": "gemma-4-e4b-it-4bit",
            "llm_intent_fast_model": "gemma-4-e4b-it-4bit",
            # open_app falls back to gemma alone (see app_select.py).
            "app_select_embedder": "",
        },
        "server": {"preload": ["whisper"]},
    },
    "large": {
        "models": {
            "whisper_backend": "mlx",
            "whisper_model": "mlx-community/whisper-large-v3-turbo",
            "llm_backend": "remote",
            "llm_remote_model": "Qwen2.5-32B-Instruct-4bit",
            "llm_intent_fast_model": "gemma-4-e4b-it-4bit",
            "app_select_embedder": "BAAI/bge-m3",
        },
        "server": {"preload": ["whisper", "app_selector"]},
    },
}

# Physical memory each profile is sized for, in GB. `localai-doctor` warns
# (never fails) when the machine has less.
PROFILE_MIN_RAM_GB: dict[str, int] = {"small": 16, "large": 36}


@dataclass
class AppConfig:
    models: ModelConfig = field(default_factory=ModelConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    wake: WakeConfig = field(default_factory=WakeConfig)
    buttons: ButtonsConfig = field(default_factory=ButtonsConfig)
    data_logging: DataLoggingConfig = field(default_factory=DataLoggingConfig)
    feedback: FeedbackConfig = field(default_factory=FeedbackConfig)
    # Notes vaults available as routing destinations and write targets.
    # Empty is a valid state and means "nothing to route into" — the
    # honest answer for a fresh install, and one a router must be able to
    # express rather than being forced to pick a wrong home.
    vaults: list[VaultConfig] = field(default_factory=list)
    # Folders skills and workflows may drop files into, by label.
    outboxes: list[OutboxConfig] = field(default_factory=list)
    workflows: WorkflowsConfig = field(default_factory=lambda: WorkflowsConfig())
    server: ServerConfig = field(default_factory=ServerConfig)
    # Which PROFILES preset filled in the defaults; "" = none.
    profile: str = ""
    models_dir: str = "~/.local/share/localai/models"
    system_prompt: str = "You are a helpful assistant. Be concise."


def _merge_dict(base: dict, override: dict) -> dict:
    """Recursively merge override into base."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _merge_dict(base[key], value)
        else:
            base[key] = value
    return base


def apply_profile(data: dict) -> dict:
    """`data` laid over the preset its `profile:` names. No profile key (or
    an empty one) returns `data` unchanged; an unknown name raises, because
    silently running a 32B on a 16GB machine is the failure this exists to
    prevent."""
    name = str(data.get("profile") or "").strip()
    if not name:
        return data
    if name not in PROFILES:
        raise ValueError(
            f"unknown profile {name!r}; expected one of: {', '.join(sorted(PROFILES))}"
        )
    return _merge_dict(copy.deepcopy(PROFILES[name]), data)


def _dict_to_config(data: dict) -> AppConfig:
    """Convert a flat/nested dict to AppConfig."""
    data = apply_profile(data)
    models = ModelConfig(**data.get("models", {}))
    audio = AudioConfig(**data.get("audio", {}))
    wake = WakeConfig(**data.get("wake", {}))
    buttons = ButtonsConfig(**data.get("buttons", {}))
    data_logging = DataLoggingConfig(**data.get("data_logging", {}))
    feedback = FeedbackConfig(**data.get("feedback", {}))
    vaults = [VaultConfig(**v) for v in (data.get("vaults") or [])]
    outboxes = [OutboxConfig(**o) for o in (data.get("outboxes") or [])]
    workflows = WorkflowsConfig(**(data.get("workflows") or {}))
    server = ServerConfig(**(data.get("server") or {}))
    return AppConfig(
        models=models,
        audio=audio,
        wake=wake,
        buttons=buttons,
        data_logging=data_logging,
        feedback=feedback,
        vaults=vaults,
        outboxes=outboxes,
        workflows=workflows,
        server=server,
        profile=str(data.get("profile") or "").strip(),
        models_dir=data.get("models_dir", AppConfig.models_dir),
        system_prompt=data.get("system_prompt", AppConfig.system_prompt),
    )


def get_config_path() -> Path:
    return Path(os.environ.get("LOCALAI_CONFIG", "~/.config/localai/config.yaml")).expanduser()


def load_config() -> AppConfig:
    """Load configuration from YAML file, falling back to defaults."""
    config_path = get_config_path()
    if config_path.exists():
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
        return _dict_to_config(data)
    return AppConfig()


def get_models_dir(config: AppConfig) -> Path:
    """Return the resolved models directory, creating it if needed."""
    models_dir = Path(config.models_dir).expanduser()
    models_dir.mkdir(parents=True, exist_ok=True)
    return models_dir
