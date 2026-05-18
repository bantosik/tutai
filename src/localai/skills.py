"""Skill registry — markdown-defined trigger registry for the voice pipeline.

A skill is a markdown file with YAML frontmatter:

    ---
    name: voice_note
    description: Zapisuje dyktowaną notatkę do macOS Notes.
    triggers:
      - "zanotuj"
      - "zapisz notatkę"
      - "do inboxa"
    capture:
      silence_s: 4.0
      max_s: 180.0
    dispatch:
      kind: note
    permissions:
      - notes.create
      - notify
    ---

    (body — documentation/prompt template, currently informational only)

Triggers are literal phrases. `*` at the end of a whitespace-separated word
expands to `\\w*` (so `dyktuj*` matches dyktuj, dyktuję, dyktuje). Compilation
also tolerates leading whitespace, one short (≤5 char) hallucinated word
before the phrase (Whisper LM-bias prepends "Pies"/"To"/etc. on quiet
preroll), trailing connectors (comma/colon/dash), and an optional Polish
"że" / English "that" right after the trigger phrase — so `"zanotuj"`
matches `zanotuj X`, `zanotuj że X`, and `To zanotuj X`, with the
prefix-stripper removing everything up to the body.

Built-in skills ship in `localai/skills_builtin/*.md`. User skills live in
`~/.config/localai/skills/*.md` and override built-ins by `name`. The
registry watches both directories with 2-second polling — edit a skill
file, save, next utterance picks it up. Zero restarts.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from localai.wake_listener import CaptureProfile

logger = logging.getLogger(__name__)


def _log(msg: str) -> None:
    print(f"[skills] {msg}", file=sys.stderr, flush=True)


# Permission requirements per dispatch kind. Skills must declare these in
# their `permissions:` list to be allowed to use the corresponding dispatch
# action. For now this is enforced as a warning (skill still runs); once the
# space of dispatch kinds expands and a community marketplace lands, this
# becomes a hard refuse.
#
# `note` / `dictation` are static — kind alone determines what's needed.
# `llm` is dynamic — required permissions depend on the skill's declared
# `inputs:` and `output:` (a translate skill that reads/writes clipboard
# needs different perms than a summarize skill that writes to the vault).
_DISPATCH_PERMISSIONS: dict[str, frozenset[str]] = {
    "note": frozenset({"notes.create", "notify"}),
    "dictation": frozenset({"clipboard.write", "notify"}),
    "llm": frozenset({"llm.complete"}),  # base; required_permissions() adds more
}


def required_permissions(dispatch: dict[str, Any]) -> set[str]:
    """Compute the set of permissions a skill needs for its declared
    dispatch. For static kinds (note, dictation) this is just the base;
    for `llm` it depends on inputs (`clipboard.read` if reads clipboard,
    etc.) and output (`clipboard.write` for clipboard sinks, `notify` for
    notification sinks, etc.)."""
    kind = dispatch.get("kind", "unknown")
    base = set(_DISPATCH_PERMISSIONS.get(kind, set()))
    if kind != "llm":
        return base
    inputs = set(dispatch.get("inputs", []) or [])
    output = str(dispatch.get("output", "") or "")
    if "clipboard" in inputs:
        base.add("clipboard.read")
    if "frontmost" in inputs:
        base.add("frontmost.read")
    # Output is a string; "clipboard+notification" should grant both.
    if "clipboard" in output:
        base.add("clipboard.write")
    if "notification" in output or output == "notification":
        base.add("notify")
    if "vault" in output:
        base.add("vault.write")
    if "speak" in output:
        base.add("tts.synthesize")
    return base


@dataclass
class Skill:
    """Parsed skill definition. Carries everything WakeListener and Pipeline
    need to detect, capture, and dispatch a triggered utterance."""

    name: str
    description: str
    triggers: list[str]
    capture: CaptureProfile
    dispatch: dict[str, Any]
    permissions: list[str]
    body: str
    source_path: Path
    # Optional per-skill LLM backend label (e.g. "gemma", "default"). Only
    # meaningful for `kind: llm` skills; ignored for note/dictation. Pipeline
    # resolves the label to a concrete model identifier passed to /llm via
    # its `model` field — letting short transformations (translate/rephrase/
    # summarize) run on a small model while reasoning-heavy skills stay on
    # the default 32B.
    backend: str | None = None
    # Compiled prefix-matching regexes, one per trigger phrase. Built at
    # parse time so registry.match() doesn't recompile on every utterance.
    compiled_triggers: list[re.Pattern[str]] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.dispatch.get("kind", "unknown")

    def missing_permissions(self) -> set[str]:
        """Permissions required by this skill's dispatch (kind + inputs +
        output) that aren't declared in the skill's frontmatter. Empty
        set means everything required is granted."""
        return required_permissions(self.dispatch) - set(self.permissions)


@dataclass
class SkillMatch:
    """Result of registry.match — the matched skill plus the regex hit
    metadata needed to strip the trigger prefix from the final transcript."""

    skill: Skill
    pattern: re.Pattern[str]
    prefix_match: str  # the literal text that the pattern consumed


def _compile_trigger(phrase: str) -> re.Pattern[str]:
    """Turn a literal trigger phrase into a prefix-matching regex.

    Rules:
      - Leading whitespace tolerated.
      - One short (≤5 char) hallucinated word may precede the phrase —
        Whisper's LM-bias inserts plausible filler ("Pies"/"Tak"/"To")
        before the real command when prefix audio starts with quiet
        preroll. The 5-char cap keeps real command verbs ("Otwórz",
        "Uruchom") from being swallowed.
      - Each whitespace-separated word is escaped, except a trailing `*`
        which expands to `\\w*` (matches the rest of an inflected stem).
      - After the matched phrase: word boundary + optional connectors
        (space, comma, colon, period, dash) + optional Polish "że" /
        English "that" (so "zanotuj X" and "zanotuj że X" both produce
        the same body after stripping).
      - Case insensitive.
    """
    parts = phrase.strip().split()
    if not parts:
        raise ValueError(f"empty trigger phrase: {phrase!r}")
    escaped_parts: list[str] = []
    for p in parts:
        if p.endswith("*"):
            escaped_parts.append(re.escape(p[:-1]) + r"\w*")
        else:
            escaped_parts.append(re.escape(p))
    body = r"\s+".join(escaped_parts)
    pattern = rf"^\s*(?:\w{{1,5}}\s+)?{body}\b[\s,:.\-]*(?:że\s+|that\s+)?"
    return re.compile(pattern, re.IGNORECASE)


def _parse_capture(raw: dict | None, fallback: CaptureProfile) -> CaptureProfile:
    if not raw:
        return fallback
    return CaptureProfile(
        silence_s=float(raw.get("silence_s", fallback.silence_s)),
        max_s=float(raw.get("max_s", fallback.max_s)),
    )


def parse_skill_file(path: Path) -> Skill:
    """Parse a single skill markdown file. Raises ValueError on malformed
    frontmatter or missing required fields."""
    text = path.read_text(encoding="utf-8")
    if not text.lstrip().startswith("---"):
        raise ValueError(f"{path}: missing YAML frontmatter")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"{path}: malformed frontmatter (need three '---' sections)")
    fm = yaml.safe_load(parts[1]) or {}
    body = parts[2].strip()

    name = fm.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{path}: 'name' is required and must be a non-empty string")

    triggers = fm.get("triggers", [])
    if not isinstance(triggers, list) or not triggers:
        raise ValueError(f"{path}: 'triggers' must be a non-empty list")
    if not all(isinstance(t, str) and t.strip() for t in triggers):
        raise ValueError(f"{path}: all triggers must be non-empty strings")

    dispatch = fm.get("dispatch", {})
    if not isinstance(dispatch, dict):
        raise ValueError(f"{path}: 'dispatch' must be a mapping (got {type(dispatch).__name__})")
    if not isinstance(dispatch.get("kind"), str):
        raise ValueError(f"{path}: 'dispatch.kind' is required and must be a string")

    permissions = fm.get("permissions", [])
    if not isinstance(permissions, list):
        raise ValueError(f"{path}: 'permissions' must be a list")

    backend_raw = fm.get("backend")
    if backend_raw is not None and not isinstance(backend_raw, str):
        raise ValueError(f"{path}: 'backend' must be a string when set")
    backend = backend_raw.strip() if isinstance(backend_raw, str) and backend_raw.strip() else None

    # Default capture profile is lenient — most skills are user-facing
    # and benefit from tolerance for pauses. Skills that want tight
    # behavior (e.g. open_app once it migrates) override explicitly.
    capture = _parse_capture(fm.get("capture"), CaptureProfile(silence_s=4.0, max_s=180.0))

    skill = Skill(
        name=name.strip(),
        description=str(fm.get("description", "")),
        triggers=[t.strip() for t in triggers],
        capture=capture,
        dispatch=dispatch,
        permissions=[str(p) for p in permissions],
        body=body,
        source_path=path,
        backend=backend,
    )
    # Compile triggers eagerly so a malformed trigger surfaces at load
    # time, not on the first utterance.
    skill.compiled_triggers = [_compile_trigger(t) for t in skill.triggers]
    return skill


def builtin_skills_dir() -> Path:
    """Directory holding skills shipped with the package."""
    return Path(__file__).parent / "skills_builtin"


def user_skills_dir() -> Path:
    """Directory where the user puts custom skills. Default location;
    can be overridden via LOCALAI_SKILLS_DIR env var (useful when keeping
    skills in an Obsidian vault instead of ~/.config)."""
    import os
    override = os.environ.get("LOCALAI_SKILLS_DIR")
    if override:
        return Path(override).expanduser()
    return Path("~/.config/localai/skills").expanduser()


class SkillRegistry:
    """Thread-safe registry of loaded skills with hot reload via mtime
    polling. Construction does an initial load; the watcher thread (daemon)
    polls for file changes every `poll_s` seconds and reloads on any
    add/remove/modify.

    Match priority:
      - Skills with longer trigger phrases match first (greedy: more
        specific triggers shouldn't be shadowed by shorter prefix-of
        triggers from another skill).
      - Within the same length, user skills override built-ins by name —
        loading user_dir last means later inserts win the dict slot.
    """

    def __init__(
        self,
        builtin_dir: Path | None = None,
        user_dir: Path | None = None,
        watch: bool = True,
        poll_s: float = 2.0,
    ) -> None:
        self._builtin_dir = builtin_dir if builtin_dir is not None else builtin_skills_dir()
        self._user_dir = user_dir if user_dir is not None else user_skills_dir()
        self._poll_s = poll_s
        self._lock = threading.RLock()
        self._skills: dict[str, Skill] = {}
        # Sorted list for greedy matching: (compiled_pattern, skill).
        self._compiled: list[tuple[re.Pattern[str], Skill]] = []
        # mtime+size snapshot per file path — cheap change detection.
        self._file_states: dict[Path, tuple[float, int]] = {}
        # Initial load. Errors here surface to the caller (Pipeline).
        self._reload()
        if watch:
            self._watcher = threading.Thread(
                target=self._watch_loop, daemon=True, name="skill-watcher"
            )
            self._watcher.start()

    # ── public API ───────────────────────────────────────────────────────

    def names(self) -> list[str]:
        with self._lock:
            return list(self._skills.keys())

    def get(self, name: str) -> Skill | None:
        with self._lock:
            return self._skills.get(name)

    def match(self, prefix_text: str) -> SkillMatch | None:
        """First skill whose trigger pattern matches the start of the text.
        Patterns are pre-sorted greedy (longer triggers first), so the most
        specific match wins."""
        with self._lock:
            for pattern, skill in self._compiled:
                m = pattern.match(prefix_text)
                if m is not None:
                    return SkillMatch(skill=skill, pattern=pattern, prefix_match=m.group(0))
            return None

    # ── internals ────────────────────────────────────────────────────────

    def _scan_files(self) -> dict[Path, tuple[float, int]]:
        """Snapshot of (mtime, size) for every *.md in tracked dirs. Used
        both for change detection and to drive the reload pass."""
        out: dict[Path, tuple[float, int]] = {}
        for d in (self._builtin_dir, self._user_dir):
            if not d.exists():
                continue
            for p in d.glob("*.md"):
                try:
                    st = p.stat()
                    out[p] = (st.st_mtime, st.st_size)
                except OSError:
                    continue
        return out

    def _reload(self) -> None:
        """Re-scan both directories and rebuild the skill table from
        scratch. Built-ins load first; user skills overlay (overriding
        built-ins by `name`). Greedy ordering is enforced on the compiled
        list so longer trigger phrases match before shorter ones."""
        new_state = self._scan_files()
        # Sort: built-ins before user (by directory), within each by file
        # name. This deterministic order is what enables user-override-by-
        # name semantics.
        ordered_paths = sorted(
            new_state.keys(),
            key=lambda p: (0 if p.is_relative_to(self._builtin_dir) else 1, p.name),
        )
        new_skills: dict[str, Skill] = {}
        errors: list[str] = []
        for p in ordered_paths:
            try:
                skill = parse_skill_file(p)
            except Exception as exc:
                errors.append(f"{p.name}: {exc}")
                continue
            if skill.name in new_skills and skill.source_path != new_skills[skill.name].source_path:
                _log(f"override {skill.name}: {new_skills[skill.name].source_path} → {p}")
            new_skills[skill.name] = skill
            missing = skill.missing_permissions()
            if missing:
                _log(f"warning: skill {skill.name!r} missing permissions: {sorted(missing)}")

        # Greedy compile order: longer trigger phrases first so
        # "zanotuj że" wins over plain "zanotuj" if both exist as separate
        # skills (or in the same skill).
        compiled: list[tuple[re.Pattern[str], Skill, int]] = []
        for skill in new_skills.values():
            for trigger, pattern in zip(skill.triggers, skill.compiled_triggers):
                compiled.append((pattern, skill, len(trigger)))
        compiled.sort(key=lambda x: -x[2])  # longest first
        new_compiled = [(p, s) for p, s, _ in compiled]

        with self._lock:
            self._skills = new_skills
            self._compiled = new_compiled
            self._file_states = new_state

        _log(
            f"loaded {len(new_skills)} skills "
            f"({sum(len(s.triggers) for s in new_skills.values())} triggers): "
            + ", ".join(sorted(new_skills.keys()))
        )
        for err in errors:
            _log(f"parse error: {err}")

    def _watch_loop(self) -> None:
        """Daemon thread: poll mtimes, reload on any change. Polling
        beats fsevents/watchdog for this scale (handful of files, edits
        rare) — zero deps, sub-100B per tick."""
        while True:
            try:
                time.sleep(self._poll_s)
                current = self._scan_files()
                if current != self._file_states:
                    self._reload()
            except Exception:
                logger.exception("skill watcher tick failed")
