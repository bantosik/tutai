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


import pytest

from localai.skills import builtin_skills_dir, parse_skill_file, required_permissions


@pytest.fixture
def ask_skill():
    path = builtin_skills_dir() / "ask" / "SKILL.md"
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


# ── vault-scoped skills ──────────────────────────────────────────────────

def _write_skill(root, name: str, *, workflow: bool = False, triggers=("go",)) -> None:
    d = root / name
    d.mkdir(parents=True)
    trig = "".join(f"\n          - {t}" for t in triggers)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\nmetadata:\n  localai:\n"
        f"    triggers:{trig if triggers else ' []'}\n"
        f"    dispatch:\n      kind: llm\n"
        + ("      workflow: true\n" if workflow else "")
        + "    permissions: [llm.complete]\n---\nbody\n",
        encoding="utf-8",
    )


def test_a_vault_skill_is_scoped_to_its_vault(tmp_path) -> None:
    from localai.skills import SkillRegistry
    builtin, vault = tmp_path / "b", tmp_path / "v"
    builtin.mkdir()
    _write_skill(vault, "class-note", workflow=True, triggers=())
    r = SkillRegistry(builtin_dir=builtin, user_dir=tmp_path / "u", watch=False,
                      legacy_user_dir=tmp_path / "l", vault_dirs={"tango": vault})
    assert r.get("class-note", vault="tango") is not None
    # Never falls back to global: `class-note` in two vaults are different
    # operations, and running the wrong one silently is worse than missing.
    assert r.get("class-note") is None
    assert r.vault_names("tango") == ["class-note"]


def test_two_vaults_may_define_the_same_name(tmp_path) -> None:
    from localai.skills import SkillRegistry
    builtin = tmp_path / "b"
    builtin.mkdir()
    a, b = tmp_path / "a", tmp_path / "bb"
    _write_skill(a, "class-note", workflow=True, triggers=())
    _write_skill(b, "class-note", workflow=True, triggers=())
    r = SkillRegistry(builtin_dir=builtin, user_dir=tmp_path / "u", watch=False,
                      legacy_user_dir=tmp_path / "l",
                      vault_dirs={"one": a, "two": b})
    one = r.get("class-note", vault="one")
    two = r.get("class-note", vault="two")
    assert one is not None and two is not None
    assert one.source_path != two.source_path


def test_a_vault_skill_never_enters_the_trigger_table(tmp_path) -> None:
    # A workflow is chosen for a destination, not spoken.
    from localai.skills import SkillRegistry
    builtin = tmp_path / "b"
    builtin.mkdir()
    vault = tmp_path / "v"
    _write_skill(vault, "class-note", workflow=True, triggers=("zrób notatkę",))
    r = SkillRegistry(builtin_dir=builtin, user_dir=tmp_path / "u", watch=False,
                      legacy_user_dir=tmp_path / "l", vault_dirs={"tango": vault})
    assert r.match("zrób notatkę z zajęć") is None


def test_a_workflow_may_declare_no_triggers(tmp_path) -> None:
    from localai.skills import parse_skill_file
    vault = tmp_path / "v"
    _write_skill(vault, "class-note", workflow=True, triggers=())
    skill = parse_skill_file(vault / "class-note" / "SKILL.md")
    assert skill.is_workflow and skill.triggers == []


def test_a_non_workflow_still_requires_triggers(tmp_path) -> None:
    import pytest
    from localai.skills import parse_skill_file
    vault = tmp_path / "v"
    _write_skill(vault, "plain", workflow=False, triggers=())
    with pytest.raises(ValueError, match="triggers"):
        parse_skill_file(vault / "plain" / "SKILL.md")


def test_workflows_lists_only_the_named_vaults_own(tmp_path) -> None:
    from localai.skills import SkillRegistry
    builtin = tmp_path / "b"
    builtin.mkdir()
    a, b = tmp_path / "a", tmp_path / "bb"
    _write_skill(a, "class-note", workflow=True, triggers=())
    _write_skill(b, "acquire-source", workflow=True, triggers=())
    r = SkillRegistry(builtin_dir=builtin, user_dir=tmp_path / "u", watch=False,
                      legacy_user_dir=tmp_path / "l", vault_dirs={"one": a, "two": b})
    assert [s.name for s in r.workflows("one")] == ["class-note"]
    assert [s.name for s in r.workflows("two")] == ["acquire-source"]


# ── frontmatter delimiting ───────────────────────────────────────────────

def test_a_horizontal_rule_inside_frontmatter_does_not_truncate_it(tmp_path) -> None:
    """`---` is a markdown horizontal rule, and a skill that declares a
    markdown template will contain one.

    Splitting on the string rather than on a delimiter *line* cut the
    frontmatter off at that point — and did it silently, because the
    truncated text still parses as YAML: the skill loaded with the key
    present and its value empty. class-note's `append:` template was
    dropped exactly this way, and nothing said so.
    """
    home = tmp_path / "with-a-rule"
    home.mkdir()
    path = home / "SKILL.md"
    path.write_text(
        "---\n"
        "name: with-a-rule\n"
        "description: A skill whose dispatch carries a markdown template.\n"
        "metadata:\n"
        "  localai:\n"
        "    dispatch:\n"
        "      kind: llm\n"
        "      workflow: true\n"
        "      append: |\n"
        "        ---\n"
        "        ## Sources\n"
        "\n"
        "        {memos}\n"
        "    permissions:\n"
        "      - llm.complete\n"
        "---\n"
        "The prompt body.\n",
        encoding="utf-8",
    )
    skill = parse_skill_file(path)
    assert skill.dispatch["append"] == "---\n## Sources\n\n{memos}\n"
    assert skill.body == "The prompt body."


def test_frontmatter_with_no_closing_delimiter_is_rejected(tmp_path) -> None:
    home = tmp_path / "unterminated"
    home.mkdir()
    path = home / "SKILL.md"
    path.write_text("---\nname: unterminated\ndescription: No closing rule.\n",
                    encoding="utf-8")
    with pytest.raises(ValueError, match="frontmatter"):
        parse_skill_file(path)
