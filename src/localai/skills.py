"""Skill registry — SKILL.md-defined trigger registry for the voice pipeline.

Skills follow the Agent Skills open standard (https://agentskills.io). Each
skill lives in its own directory; the directory name equals the skill name
(kebab-case, matches `^[a-z0-9]+(-[a-z0-9]+)*$`). Inside the directory:

    voice-note/
    ├── SKILL.md       # REQUIRED — metadata + body
    ├── scripts/       # optional — executable code for kind:shell / kind:python
    ├── references/    # optional — long-form docs loaded on demand
    └── assets/        # optional — templates, data files

SKILL.md frontmatter — spec-standard fields at top level, localai-private
fields under `metadata.localai`:

    ---
    name: voice-note
    description: Saves a dictated note to macOS Notes. Use when the user says
      "zanotuj", "zanotuj że X", "zapisz notatkę", "save note", or otherwise
      asks to capture a thought.
    license: MIT
    metadata:
      localai:
        triggers:
          - "zanotuj"
          - "zanotuj że"
          - "save note"
        capture:
          silence_s: 4.0
          max_s: 180.0
        dispatch:
          kind: note
        permissions: [notes.create, notify]
    ---

    (body — prompt template for kind:llm, or human docs for kind:shell/python)

`triggers` drives mid-capture profile switching: phrases compile to
prefix-matching regexes; a hit during prefix-STT swaps the capture window
to the skill's lenient `capture` profile (so long-form notes survive
mid-sentence pauses). `*` at the end of a word expands to `\\w*` (so
`dyktuj*` matches dyktuj/dyktuje/dyktować). Compilation also tolerates
one short (≤5 char) hallucinated leading word (Whisper LM-bias preroll),
trailing connectors, and Polish `że` / English `that`.

Backward-compat shim: the parser also accepts the legacy flat layout
(`*.md` in the skills dir with top-level `triggers`/`capture`/`dispatch`/
`permissions`). Both shapes load until removal. Migration guide:
`docs/SKILL_MD_SPEC.md`.

Discovery scans:
- Built-ins: `localai/skills_builtin/*/SKILL.md` + legacy flat `*.md`.
- User: `~/.localai/skills/*/SKILL.md` (spec) and `~/.config/localai/skills/`
  (legacy); both scanned, user skills override built-ins by name.
- Vault: `<vault>/.localai/skills/*/SKILL.md` for each configured vault.
  These are *operations a vault knows how to perform on its own contents* —
  the harness invokes them rather than reimplementing them, which is what
  keeps a vault self-contained and clonable. They are kept in a separate
  table keyed by (vault, name): two vaults may both define `class-note`,
  they are different operations, and neither should shadow the other or
  the global set. They never enter the voice trigger table — a workflow is
  chosen for a destination, not spoken.

The registry watches all source directories with 2-second polling — edit
a skill file, save, next utterance picks it up. Zero restarts.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from localai.wake_listener import CaptureProfile

logger = logging.getLogger(__name__)


def _default_reporter(level: str, msg: str) -> None:
    print(f"[skills] {msg}", file=sys.stderr, flush=True)


_reporter: Callable[[str, str], None] = _default_reporter


def set_reporter(fn: Callable[[str, str], None]) -> None:
    """Choose the shape and volume of this module's own log lines.

    Set once by an entry point, the way logging is configured elsewhere.
    The menu app and the server want `[skills] …` in a log a person
    reads, inventory included; a CLI whose stderr is consumed by a
    machine wants its own shape, and — running unattended every fifteen
    minutes — wants the inventory dropped.

    That is not cosmetic for `localai-workflow`. Its output goes through
    vmpipeline's tagger, which wraps anything that is not a JSON object
    as `level: error`, so the registry announcing its skills in plain
    text would read as a fault on /status for ever; and repeated
    verbatim every pass, it would add three quarters of a million bytes
    a year to a log whose whole design is that a clean pass writes
    nothing.

    Hence two levels rather than one. `info` is inventory — which skills
    loaded, which are inactive. `warning` is something a person should
    look at: a parse error, a missing permission, a deprecated field. A
    quiet consumer may drop the first; nothing should drop the second.
    """
    global _reporter
    _reporter = fn


def _log(msg: str) -> None:
    """Inventory. Routine by definition — this is what loaded."""
    _reporter("info", msg)


def _warn(msg: str) -> None:
    """Something a person should look at."""
    _reporter("warning", msg)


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
    # Spec §5.3 execution surfaces. shell/python skills declare what they
    # touch in their dispatch.command/script; the harness validates the
    # listed permissions against the sandbox config (Phase 3) at load time.
    "shell": frozenset({"shell.exec"}),
    "python": frozenset({"shell.exec"}),
}


def required_permissions(dispatch: dict[str, Any]) -> set[str]:
    """Compute the set of permissions a skill needs for its declared
    dispatch. For static kinds (note, dictation) this is just the base;
    for `llm` it depends on inputs (`clipboard.read` if reads clipboard,
    etc.) and output (`clipboard.write` for clipboard sinks, `notify` for
    notification sinks, etc.)."""
    kind = dispatch.get("kind", "unknown")
    base = set(_DISPATCH_PERMISSIONS.get(kind, set()))
    # Any kind: a script gets the folder's path, an LLM skill its response
    # written there.
    if dispatch.get("outbox") or "outbox" in str(dispatch.get("output", "") or ""):
        base.add("outbox.write")
    if kind != "llm":
        return base
    inputs = set(dispatch.get("inputs", []) or [])
    output = str(dispatch.get("output", "") or "")
    if "clipboard" in inputs:
        base.add("clipboard.read")
    if "selection" in inputs:
        # Selection falls back to the clipboard when empty/unavailable,
        # so it implies clipboard.read as well.
        base.update({"selection.read", "clipboard.read"})
    if "frontmost" in inputs:
        base.add("frontmost.read")
    # Output is a string; "clipboard+notification" should grant both.
    if "clipboard" in output:
        base.add("clipboard.write")
    if "notification" in output or output == "notification":
        base.add("notify")
    if "vault" in output:
        base.add("vault.write")
    if "inbox" in output:
        # inbox sinks also flash a brief "queued" notification.
        base.update({"inbox.write", "notify"})
    if "speak" in output:
        base.add("tts.synthesize")
    return base


# Spec §3.1: kebab-case name regex.
# The closing delimiter is a line that is *exactly* `---`. Splitting on the
# string instead — `text.split("---", 2)`, which this used to do — truncates
# the frontmatter at the first `---` anywhere inside it, including one
# indented inside a block scalar. That is a markdown horizontal rule, which
# is an ordinary thing to want in a template a skill declares; and the
# failure is silent, because the truncated text still parses as YAML and the
# skill loads with the key present and its value quietly empty.
_FRONTMATTER = re.compile(r"---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n(.*)",
                          re.DOTALL)

_SPEC_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# Legacy snake_case (accepted by shim, warned).
_LEGACY_NAME_RE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")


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

    # ── Spec §3.2 optional top-level fields ─────────────────────────────
    license: str | None = None
    compatibility: str | None = None

    # ── Spec §5.4 / §5.5 — shell-class skill extensions ─────────────────
    # Free-form dicts; harness only acts on the keys it knows about.
    requires: dict[str, Any] = field(default_factory=dict)
    install: list[dict[str, Any]] = field(default_factory=list)
    sandbox: dict[str, Any] = field(default_factory=dict)

    # Name of the vault this skill came from, for skills discovered under
    # `<vault>/.localai/skills/`. None for global skills. A vault skill is
    # an operation that vault knows how to perform on its own contents —
    # the harness invokes it, it does not reimplement it.
    vault: str | None = None

    # Set by SkillRegistry after dep resolution (Phase 2). When non-empty
    # the skill is marked inactive — appears in /skills with a reason,
    # never selected by the gemma classifier, never trigger-matches.
    inactive_reason: str | None = None

    @property
    def kind(self) -> str:
        return self.dispatch.get("kind", "unknown")

    @property
    def is_workflow(self) -> bool:
        """Runs against items already in the system rather than against an
        utterance. Workflows are never voice-triggerable: they are chosen
        for a destination, not spoken."""
        return bool(self.dispatch.get("workflow"))

    @property
    def bundle_dir(self) -> Path:
        """Directory holding optional scripts/, references/, assets/. For
        spec-layout skills this is the parent of SKILL.md; for legacy
        flat files there is no bundle — returns the file's parent (safe
        but nothing useful is there)."""
        return self.source_path.parent

    @property
    def is_active(self) -> bool:
        return self.inactive_reason is None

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
    """Parse a SKILL.md (spec layout) or legacy flat *.md skill file.

    Reads spec-standard fields (`name`, `description`, `license`,
    `compatibility`) from the top level of frontmatter. Reads
    localai-private fields (`triggers`, `capture`, `dispatch`,
    `permissions`, `backend`, `requires`, `install`, `sandbox`) from
    `metadata.localai.*` with a fallback to top-level keys for the
    legacy layout. Top-level fallbacks log a deprecation note.

    Raises ValueError on malformed frontmatter, missing required fields,
    name-regex violation, or kind/dir mismatch."""
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER.match(text.lstrip())
    if match is None:
        raise ValueError(f"{path}: missing or malformed YAML frontmatter "
                         "(need an opening '---' line and a closing one)")
    fm = yaml.safe_load(match.group(1)) or {}
    body = match.group(2).strip()

    # ── Spec-standard top-level fields ────────────────────────────────
    name = fm.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{path}: 'name' is required and must be a non-empty string")
    name = name.strip()

    if _SPEC_NAME_RE.match(name):
        pass  # spec-compliant kebab-case
    elif _LEGACY_NAME_RE.match(name):
        _warn(
            f"deprecated: {path.name} uses snake_case name {name!r}; "
            f"rename to kebab-case per https://agentskills.io/specification"
        )
    else:
        raise ValueError(
            f"{path}: 'name' must match {_SPEC_NAME_RE.pattern} "
            f"(or legacy {_LEGACY_NAME_RE.pattern})"
        )

    # Spec §3.1: SKILL.md name must match its parent directory.
    if path.name == "SKILL.md" and name != path.parent.name:
        raise ValueError(
            f"{path}: 'name' ({name!r}) must equal parent directory name "
            f"({path.parent.name!r}) per Agent Skills spec §3.1"
        )

    description = str(fm.get("description", ""))
    if "<" in description or ">" in description:
        # Spec §3.1: prompt-injection guard. Warn, don't fail — some skills
        # legitimately use angle brackets (e.g. "<url>") in their human text.
        _warn(f"warning: {path.name} description contains '<' or '>' — prompt-injection risk")

    license_str = fm.get("license")
    license_str = license_str.strip() if isinstance(license_str, str) and license_str.strip() else None

    compatibility = fm.get("compatibility")
    compatibility = (
        compatibility.strip()
        if isinstance(compatibility, str) and compatibility.strip()
        else None
    )

    # ── localai-private fields: prefer metadata.localai, fall back to top-level ─
    metadata = fm.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError(f"{path}: 'metadata' must be a mapping if present")
    meta_localai = metadata.get("localai") or {}
    if not isinstance(meta_localai, dict):
        raise ValueError(f"{path}: 'metadata.localai' must be a mapping if present")

    legacy_keys_used: list[str] = []

    def _field(key: str, default: Any = None) -> Any:
        """Read a localai-private field, preferring metadata.localai over
        top-level. Track which legacy keys were used so we can log a
        single deprecation note per file."""
        if key in meta_localai:
            return meta_localai[key]
        if key in fm:
            legacy_keys_used.append(key)
            return fm[key]
        return default

    dispatch = _field("dispatch", {})
    if not isinstance(dispatch, dict):
        raise ValueError(f"{path}: 'dispatch' must be a mapping (got {type(dispatch).__name__})")
    if not isinstance(dispatch.get("kind"), str):
        raise ValueError(f"{path}: 'dispatch.kind' is required and must be a string")

    triggers = _field("triggers", [])
    if not isinstance(triggers, list):
        raise ValueError(f"{path}: 'triggers' must be a list (under metadata.localai)")
    # A workflow runs against items already in the system and is chosen for
    # a destination, not spoken — so it has no triggers, and requiring one
    # would mean inventing a phrase nobody should ever say.
    if not triggers and not dispatch.get("workflow"):
        raise ValueError(
            f"{path}: 'triggers' must be a non-empty list "
            "(under metadata.localai) unless dispatch.workflow is true"
        )
    if not all(isinstance(t, str) and t.strip() for t in triggers):
        raise ValueError(f"{path}: all triggers must be non-empty strings")

    permissions = _field("permissions", [])
    if not isinstance(permissions, list):
        raise ValueError(f"{path}: 'permissions' must be a list")

    backend_raw = _field("backend")
    if backend_raw is not None and not isinstance(backend_raw, str):
        raise ValueError(f"{path}: 'backend' must be a string when set")
    backend = backend_raw.strip() if isinstance(backend_raw, str) and backend_raw.strip() else None

    # Phase 2: requires / install / sandbox (parsed unconditionally; only
    # acted on for shell-class kinds in pipeline + registry).
    requires = _field("requires", {})
    if not isinstance(requires, dict):
        raise ValueError(f"{path}: 'requires' must be a mapping if present")

    install = _field("install", [])
    if not isinstance(install, list):
        raise ValueError(f"{path}: 'install' must be a list if present")
    if not all(isinstance(step, dict) for step in install):
        raise ValueError(f"{path}: every 'install' step must be a mapping")

    sandbox = _field("sandbox", {})
    if not isinstance(sandbox, dict):
        raise ValueError(f"{path}: 'sandbox' must be a mapping if present")

    # Default capture profile is lenient — most skills are user-facing
    # and benefit from tolerance for pauses. Skills that want tight
    # behavior (e.g. open_app once it migrates) override explicitly.
    capture = _parse_capture(_field("capture"), CaptureProfile(silence_s=4.0, max_s=180.0))

    if legacy_keys_used:
        _warn(
            f"deprecated: {path.name} reads {sorted(set(legacy_keys_used))} from "
            f"top-level; nest under metadata.localai per Agent Skills spec §5"
        )

    skill = Skill(
        name=name,
        description=description,
        triggers=[t.strip() for t in triggers],
        capture=capture,
        dispatch=dispatch,
        permissions=[str(p) for p in permissions],
        body=body,
        source_path=path,
        backend=backend,
        license=license_str,
        compatibility=compatibility,
        requires=requires,
        install=install,
        sandbox=sandbox,
    )
    # Compile triggers eagerly so a malformed trigger surfaces at load
    # time, not on the first utterance.
    skill.compiled_triggers = [_compile_trigger(t) for t in skill.triggers]
    return skill


def builtin_skills_dir() -> Path:
    """Directory holding skills shipped with the package."""
    return Path(__file__).parent / "skills_builtin"


def user_skills_dir() -> Path:
    """Primary user skills directory (spec location). Per Agent Skills
    spec §4, host runtimes choose `~/.<host>/skills/`; localai's slot is
    `~/.localai/skills/`. Override with LOCALAI_SKILLS_DIR (useful when
    keeping skills in an Obsidian vault)."""
    import os
    override = os.environ.get("LOCALAI_SKILLS_DIR")
    if override:
        return Path(override).expanduser()
    return Path("~/.localai/skills").expanduser()


def legacy_user_skills_dir() -> Path:
    """Pre-spec user skills location (`~/.config/localai/skills/`). Still
    scanned for backward compat; remove once users migrate. Returns the
    same path as user_skills_dir() if LOCALAI_SKILLS_DIR is overridden
    (no second location to scan)."""
    import os
    if os.environ.get("LOCALAI_SKILLS_DIR"):
        return user_skills_dir()
    return Path("~/.config/localai/skills").expanduser()


def vault_skill_dirs() -> dict[str, Path]:
    """`{vault name: <vault>/.localai/skills}` for every configured vault.

    Included whether or not the directory exists yet, so creating one is
    picked up by the watcher rather than needing a restart — the scan
    already skips paths that are not there.

    Config is imported lazily: this module is loaded by the wake path on
    every start and has no other reason to read config.
    """
    from localai.config import load_config

    return {
        v.name: v.resolved_path / ".localai" / "skills"
        for v in load_config().vaults
    }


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
        legacy_user_dir: Path | None = None,
        vault_dirs: dict[str, Path] | None = None,
    ) -> None:
        self._builtin_dir = builtin_dir if builtin_dir is not None else builtin_skills_dir()
        self._user_dir = user_dir if user_dir is not None else user_skills_dir()
        # Pre-spec location, still scanned for backward compat. None or
        # equal-to-user_dir means "no second location to scan".
        legacy = legacy_user_dir if legacy_user_dir is not None else legacy_user_skills_dir()
        self._legacy_user_dir = legacy if legacy != self._user_dir else None
        # {vault name: <vault>/.localai/skills}. Scanned like any other
        # skill directory, but kept in a separate table: two vaults may
        # both define `class-note` and neither should win, and a vault
        # operation must never end up in the voice trigger table.
        self._vault_dirs = dict(vault_dirs or {})
        self._poll_s = poll_s
        self._lock = threading.RLock()
        self._skills: dict[str, Skill] = {}
        # {(vault, name): Skill} — vault-scoped, never merged into _skills.
        self._vault_skills: dict[tuple[str, str], Skill] = {}
        # Sorted list for greedy matching: (compiled_pattern, skill). Only
        # active skills (inactive_reason is None) appear here.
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

    def get(self, name: str, vault: str | None = None) -> Skill | None:
        """A global skill, or a vault's own when `vault` is given. Vault
        skills never fall back to global: `class-note` in the tango vault
        and `class-note` somewhere else are different operations, and
        silently running the wrong one is worse than not finding it."""
        with self._lock:
            if vault is not None:
                return self._vault_skills.get((vault, name))
            return self._skills.get(name)

    def vault_names(self, vault: str) -> list[str]:
        with self._lock:
            return sorted(n for v, n in self._vault_skills if v == vault)

    def workflows(self, vault: str | None = None) -> list[Skill]:
        """Workflow skills, optionally restricted to one vault. Global
        workflows apply anywhere; a vault's apply only to it."""
        with self._lock:
            out = [s for s in self._skills.values() if s.is_workflow and s.is_active]
            if vault is not None:
                out += [s for (v, _), s in self._vault_skills.items()
                        if v == vault and s.is_workflow and s.is_active]
            return sorted(out, key=lambda s: s.name)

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
        """Snapshot of (mtime, size) for every skill file in tracked dirs.
        Discovers two layouts:
          - Spec: `<dir>/<name>/SKILL.md` (Agent Skills standard)
          - Legacy: `<dir>/<name>.md` (flat, pre-spec)
        Used both for change detection and to drive the reload pass."""
        out: dict[Path, tuple[float, int]] = {}
        dirs = [self._builtin_dir, self._user_dir]
        if self._legacy_user_dir is not None:
            dirs.append(self._legacy_user_dir)
        dirs.extend(self._vault_dirs.values())
        for d in dirs:
            if not d.exists():
                continue
            # Spec layout: <dir>/<name>/SKILL.md
            for p in d.glob("*/SKILL.md"):
                try:
                    st = p.stat()
                    out[p] = (st.st_mtime, st.st_size)
                except OSError:
                    continue
            # Legacy flat layout: <dir>/<name>.md
            for p in d.glob("*.md"):
                # Skip top-level README.md / NOTES.md / etc. that aren't skills.
                # A real skill file starts with YAML frontmatter on line 1.
                try:
                    with p.open("r", encoding="utf-8") as f:
                        first = f.readline().strip()
                    if first != "---":
                        continue
                    st = p.stat()
                    out[p] = (st.st_mtime, st.st_size)
                except OSError:
                    continue
        return out

    def _vault_for(self, p: Path) -> str | None:
        """Which vault a skill file belongs to, or None for a global one."""
        for name, d in self._vault_dirs.items():
            try:
                if p.is_relative_to(d):
                    return name
            except ValueError:
                continue
        return None

    def _dir_rank(self, p: Path) -> int:
        """Lower rank = loaded first = lower override priority. Spec user
        dir overrides legacy user dir; both override built-ins."""
        if p.is_relative_to(self._builtin_dir):
            return 0
        if self._legacy_user_dir is not None and p.is_relative_to(self._legacy_user_dir):
            return 1
        if p.is_relative_to(self._user_dir):
            return 2
        return 3  # unexpected; rank below user but above nothing

    def _reload(self) -> None:
        """Re-scan all directories and rebuild the skill table from
        scratch. Load order (low priority → high): built-ins, legacy user
        dir, spec user dir. Later loads override earlier by `name`.
        Greedy ordering is enforced on the compiled list so longer trigger
        phrases match before shorter ones."""
        new_state = self._scan_files()
        ordered_paths = sorted(
            new_state.keys(),
            key=lambda p: (self._dir_rank(p), p.name),
        )
        new_skills: dict[str, Skill] = {}
        new_vault_skills: dict[tuple[str, str], Skill] = {}
        errors: list[str] = []
        for p in ordered_paths:
            try:
                skill = parse_skill_file(p)
            except Exception as exc:
                errors.append(f"{p.parent.name}/{p.name}: {exc}")
                continue
            vault = self._vault_for(p)
            if vault is not None:
                # Vault skills live in their own table. Two vaults may both
                # define `class-note`; they are different operations and
                # neither should shadow the other, or the global one.
                skill.vault = vault
                new_vault_skills[(vault, skill.name)] = skill
                missing = skill.missing_permissions()
                if missing:
                    _warn(f"warning: skill {vault}/{skill.name!r} missing permissions: {sorted(missing)}")
                _resolve_requires(skill)
                continue
            if skill.name in new_skills and skill.source_path != new_skills[skill.name].source_path:
                _warn(f"override {skill.name}: {new_skills[skill.name].source_path} → {p}")
            new_skills[skill.name] = skill
            missing = skill.missing_permissions()
            if missing:
                _warn(f"warning: skill {skill.name!r} missing permissions: {sorted(missing)}")
            # Phase 2: resolve declared requires (bins on PATH, env vars).
            # Marks the skill inactive if anything is missing AND surfaces
            # the user-runnable install command from `install:` if present.
            _resolve_requires(skill)

        # Greedy compile order: longer trigger phrases first so
        # "zanotuj że" wins over plain "zanotuj" if both exist as separate
        # skills. Inactive skills (deps missing, etc.) are excluded from
        # the match table so they never fire.
        compiled: list[tuple[re.Pattern[str], Skill, int]] = []
        for skill in new_skills.values():
            if not skill.is_active:
                continue
            for trigger, pattern in zip(skill.triggers, skill.compiled_triggers):
                compiled.append((pattern, skill, len(trigger)))
        compiled.sort(key=lambda x: -x[2])  # longest first
        new_compiled = [(p, s) for p, s, _ in compiled]

        with self._lock:
            self._skills = new_skills
            self._vault_skills = new_vault_skills
            self._compiled = new_compiled
            self._file_states = new_state

        active = [n for n, s in new_skills.items() if s.is_active]
        inactive = [(n, s.inactive_reason) for n, s in new_skills.items() if not s.is_active]
        _log(
            f"loaded {len(active)} active skills "
            f"({sum(len(s.triggers) for s in new_skills.values() if s.is_active)} triggers): "
            + ", ".join(sorted(active))
        )
        if new_vault_skills:
            by_vault: dict[str, list[str]] = {}
            for (vault, name), sk in new_vault_skills.items():
                by_vault.setdefault(vault, []).append(
                    name + ("" if sk.is_active else " (inactive)")
                )
            for vault, names in sorted(by_vault.items()):
                _log(f"vault {vault}: {', '.join(sorted(names))}")
        for name, reason in inactive:
            _log(f"inactive: {name} ({reason})")
        for err in errors:
            _warn(f"parse error: {err}")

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


# ─── Phase 2: dependency resolution (spec §5.4) ──────────────────────────


def _format_install_hint(install_step: dict[str, Any]) -> str:
    """Render an install step (uv/pipx/brew/apt/npm/pip/system) as a
    shell command the user can copy-paste. Phase 2 policy: SHOW, don't
    run. Auto-install is a deliberate non-feature for v1 — a 30-second
    pip-install kicked off by a voice command with no feedback is a
    worse failure mode than a one-time visible install prompt."""
    kind = install_step.get("kind", "?")
    isolated = bool(install_step.get("isolated", kind in {"uv", "pipx"}))
    tool_dir = "${LOCALAI_TOOL_DIR:-$HOME/.localai/tools}"
    pkg = install_step.get("package") or install_step.get("formula") or "?"
    if kind == "uv":
        if isolated:
            return f"UV_TOOL_DIR={tool_dir} uv tool install {pkg}"
        return f"uv tool install {pkg}"
    if kind == "pipx":
        return f"PIPX_HOME={tool_dir} PIPX_BIN_DIR={tool_dir}/bin pipx install {pkg}"
    if kind == "pip":
        return f"pip install --user {pkg}"
    if kind == "brew":
        return f"brew install {pkg}"
    if kind == "apt":
        return f"sudo apt-get install -y {pkg}"
    if kind == "npm":
        return f"npm install -g {pkg}"
    if kind == "system":
        return f"# install {pkg} via your system package manager"
    return f"# unknown install kind: {kind} (package={pkg})"


def _resolve_requires(skill: Skill) -> None:
    """Check `requires` against the host: bins on PATH, env vars in the
    environment. If anything is missing, set skill.inactive_reason and
    log the first applicable `install:` step as a copy-paste hint.

    Phase 2 policy: SHOW the install command, don't run it. The user
    gets a clear "this skill needs <X>; run <command> to enable it"
    message and chooses. No skill is silently installed under a voice
    command.

    Skills with empty `requires` are unaffected — this is the common
    case for `kind: llm` skills (the LLM backend is a global dep
    managed at the harness level, not per-skill).
    """
    import os
    import shutil

    req = skill.requires or {}
    if not req:
        return

    missing_bins: list[str] = []
    for binary in req.get("bins", []) or []:
        # Spec §5.4.1: check the localai tool dir first (where isolated
        # uv installs land), then fall back to system PATH.
        tool_dir = os.environ.get("LOCALAI_TOOL_DIR", os.path.expanduser("~/.localai/tools"))
        tool_bin = os.path.join(tool_dir, "bin", str(binary))
        if os.path.isfile(tool_bin) and os.access(tool_bin, os.X_OK):
            continue
        if shutil.which(str(binary)) is None:
            missing_bins.append(str(binary))

    missing_env: list[str] = []
    for var in req.get("env", []) or []:
        if not os.environ.get(str(var)):
            missing_env.append(str(var))

    if not missing_bins and not missing_env:
        return

    parts: list[str] = []
    if missing_bins:
        parts.append(f"bins not found: {missing_bins}")
    if missing_env:
        parts.append(f"env vars unset: {missing_env}")
    skill.inactive_reason = "; ".join(parts)

    # Surface install hints for missing bins from the first applicable
    # install step. The harness doesn't pick by OS yet — that's Phase 3.
    if missing_bins and skill.install:
        for step in skill.install:
            hint = _format_install_hint(step)
            _warn(f"skill {skill.name!r} install hint: {hint}")
            break  # one hint per skill is enough; user can read SKILL.md for alternatives
