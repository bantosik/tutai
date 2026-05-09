"""Guard the ASK skill's TTS wiring + the permission mapping behind it.

Regressions this guards against:
  - Someone strips `speak` from ASK's `output:` and the spoken response
    silently disappears. The permission system would still pass (no
    missing perms) so nothing else flags it.
  - `required_permissions()` no longer maps `speak` → `tts.synthesize`,
    so a future skill declaring `speak` runs without the perm being
    flagged as missing — quietly losing the audit trail.
  - Frontmatter parsing is broken in a way that loses the output spec
    (it's a string, easy to typo or drop on a refactor).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from localai.skills import builtin_skills_dir, parse_skill_file, required_permissions


@pytest.fixture
def ask_skill():
    path = builtin_skills_dir() / "ask.md"
    assert path.exists(), f"built-in ASK skill missing at {path}"
    return parse_skill_file(path)


def test_ask_speaks(ask_skill) -> None:
    """ASK answers questions out loud — `speak` must be in the output spec."""
    output = ask_skill.dispatch.get("output", "")
    assert "speak" in output, (
        f"ASK skill lost its `speak` output sink (got output={output!r}). "
        "Without `speak` the LLM response only goes to clipboard + notification, "
        "and the user no longer hears the answer."
    )


def test_ask_declares_tts_permission(ask_skill) -> None:
    """ASK's frontmatter must declare `tts.synthesize` so the audit log
    of skill permissions stays accurate."""
    assert "tts.synthesize" in ask_skill.permissions, (
        f"ASK skill output uses `speak` but doesn't declare `tts.synthesize`. "
        f"Permissions: {ask_skill.permissions}"
    )


def test_ask_no_missing_permissions(ask_skill) -> None:
    """missing_permissions() should be empty — every required perm is
    declared in frontmatter. Catches both directions of drift: a new
    required perm not yet declared, or a declared perm being silently
    pruned."""
    missing = ask_skill.missing_permissions()
    assert missing == set(), f"ASK skill is missing permissions: {missing}"


def test_speak_output_requires_tts_permission() -> None:
    """The static mapping in `required_permissions()` must include the
    speak → tts.synthesize edge — that's how the audit log learns what
    a skill needs."""
    perms = required_permissions({"kind": "llm", "output": "clipboard+speak"})
    assert "tts.synthesize" in perms, (
        f"required_permissions() lost the speak→tts.synthesize mapping. "
        f"Computed perms: {sorted(perms)}"
    )


def test_speak_token_compounds_with_others() -> None:
    """`output:` is a `+`-joined string; the `speak` substring check must
    survive composition with clipboard/notification."""
    perms = required_permissions(
        {"kind": "llm", "output": "clipboard+notification+speak"}
    )
    assert {"clipboard.write", "notify", "tts.synthesize", "llm.complete"}.issubset(perms)


def test_no_speak_no_tts_permission() -> None:
    """Negative: skills without speak must NOT incur the tts.synthesize
    permission. Otherwise every llm skill would falsely require it."""
    perms = required_permissions(
        {"kind": "llm", "output": "clipboard+notification"}
    )
    assert "tts.synthesize" not in perms
