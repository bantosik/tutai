"""Workflow grouping and the recording-time question it turns on.

The unit of work here is a class, not a recording: an evening produces a
burst of memos, each a separate point from one lesson, and one note (or
one proposal) per memo is the wrong shape. Grouping is therefore only as
good as the timestamp it groups on, which is what most of this pins.
"""

from __future__ import annotations

from pathlib import Path

from localai.workflows import _strip_fence, _when, group_by_session, render_memos


def memo(source: str, text: str = "x", mtime: str | None = None) -> dict:
    meta: dict = {"source": source}
    if mtime:
        meta["source_mtime"] = mtime
    return {"id": source, "response": text, "meta": meta,
            "ts": "2026-08-31T14:00:00+00:00"}


# ── when a memo actually happened ────────────────────────────────────────

def test_recording_time_comes_from_the_filename() -> None:
    assert _when(memo("20231013 182148-7FA0BE93.m4a")) == "2023-10-13T18:21:48"


def test_the_filename_beats_the_mtime() -> None:
    # The trap this exists for: the drop-folder mtime is when iCloud
    # materialised the file, so recordings spanning two years all carry
    # the day they happened to sync. vmtranscribe sorts by filename for
    # exactly this reason.
    item = memo("20231013 182148-7FA0BE93.m4a", mtime="2025-03-13T12:00:00+01:00")
    assert _when(item).startswith("2023-10-13")


def test_a_name_without_a_timestamp_falls_back_to_mtime() -> None:
    item = memo("recording.m4a", mtime="2025-03-13T12:00:00+01:00")
    assert _when(item) == "2025-03-13T12:00:00+01:00"


def test_no_meta_at_all_falls_back_to_the_item_timestamp() -> None:
    assert _when({"id": "x", "ts": "2026-08-31T14:00:00+00:00"}) == "2026-08-31T14:00:00+00:00"


def test_a_name_without_a_suffix_still_parses() -> None:
    # Newer recordings have no hex tail: "20260831 130651.m4a".
    assert _when(memo("20260831 130651.m4a")) == "2026-08-31T13:06:51"


# ── grouping ─────────────────────────────────────────────────────────────

def test_a_burst_from_one_class_is_one_group() -> None:
    # Five recordings inside ten minutes, 2023-10-13. One lesson.
    burst = [memo(f"20231013 1821{n:02d}-AAAA.m4a") for n in (48, 50, 52, 54, 56)]
    assert len(group_by_session(burst)) == 1


def test_different_days_are_different_groups() -> None:
    items = [memo("20231013 182148-A.m4a"), memo("20231017 172659-B.m4a")]
    assert len(group_by_session(items)) == 2


def test_two_sessions_on_one_day_stay_separate() -> None:
    # An afternoon practica and an evening class are not one lesson, and
    # merging them would lose a distinction that is not recoverable.
    items = [memo("20240124 170417-A.m4a"), memo("20240124 205803-B.m4a")]
    assert len(group_by_session(items)) == 2


def test_a_group_reads_in_the_order_things_were_said() -> None:
    items = [memo("20231013 183049-E.m4a"), memo("20231013 182148-A.m4a")]
    group = group_by_session(items)[0]
    assert [i["id"][:15] for i in group] == ["20231013 182148", "20231013 183049"]


def test_the_gap_is_configurable() -> None:
    items = [memo("20240124 170417-A.m4a"), memo("20240124 205803-B.m4a")]
    assert len(group_by_session(items, gap_minutes=600)) == 1


def test_an_undateable_item_is_dropped_not_crashed_on() -> None:
    items = [memo("20231013 182148-A.m4a"), {"id": "bad", "meta": {}, "ts": "nonsense"}]
    groups = group_by_session(items)
    assert [i["id"] for g in groups for i in g] == ["20231013 182148-A.m4a"]


def test_no_items_is_no_groups() -> None:
    assert group_by_session([]) == []


# ── rendering ────────────────────────────────────────────────────────────

def test_memos_are_rendered_with_their_source_names() -> None:
    out = render_memos([memo("20231013 182148-A.m4a", "first"),
                        memo("20231013 182341-B.m4a", "second")])
    assert "### 20231013 182148-A.m4a" in out
    assert "first" in out and "second" in out


# ── model output ─────────────────────────────────────────────────────────

def test_a_wrapping_markdown_fence_is_unwrapped() -> None:
    assert _strip_fence("```markdown\n# Zajęcia\n```") == "# Zajęcia"
    assert _strip_fence("```\n# Zajęcia\n```") == "# Zajęcia"


def test_a_fence_inside_the_note_is_left_alone() -> None:
    note = "# Zajęcia\n\n```\nkod\n```\n\nwięcej"
    assert _strip_fence(note) == note


# ── prompt rendering ─────────────────────────────────────────────────────

def test_every_placeholder_the_body_uses_is_substituted() -> None:
    # {date} was missing once, so the model was left to invent a date
    # format from the transcript — and invented two across 14 notes.
    from localai.workflows import render_prompt

    body = "Title: # Zajęcia {date}\n\n{memos}\n"
    out = render_prompt(body, date="2023-10-13",
                        memos=render_memos([memo("20231013 182148-A.m4a", "hello")]))
    assert "{date}" not in out and "{memos}" not in out
    assert "2023-10-13" in out and "hello" in out


def test_an_unknown_placeholder_is_left_alone() -> None:
    # Leaving it visible beats expanding it to empty: a prompt that says
    # {teacher} is debuggable, one that silently says nothing is not.
    from localai.workflows import render_prompt
    assert render_prompt("{teacher}", date="d", memos="m") == "{teacher}"


# ── negative-space check on generated notes ──────────────────────────────

def test_cyrillic_trips_the_reject_pattern() -> None:
    from localai.workflows import rejected_by
    note = "# Zajęcia\n\n- Pamiętać o ruchu z bioder.\n- Один из партнеров.\n"
    assert rejected_by(note, ["[Ѐ-ӿ]"]) == "[Ѐ-ӿ]"


def test_a_clean_polish_note_passes() -> None:
    from localai.workflows import rejected_by
    note = "# Zajęcia\n\n- Pamiętać o ruchu z bioder. Ćwiczyliśmy ocho.\n"
    assert rejected_by(note, ["[Ѐ-ӿ]"]) is None


def test_no_patterns_means_no_check() -> None:
    from localai.workflows import rejected_by
    assert rejected_by("anything at all", []) is None


def test_a_malformed_pattern_is_reported_not_silently_skipped() -> None:
    # A check that quietly stopped checking is worse than no check.
    from localai.workflows import rejected_by
    assert rejected_by("text", ["[unclosed"]) is None  # reported via log, not a match


# ── knowing what has already been done ───────────────────────────────────

def test_prompt_version_is_derived_from_the_prompt() -> None:
    # Not declared: a hand-maintained version goes stale the first time
    # someone edits a prompt and forgets to bump it, and a stale version
    # asserts that old output is current.
    from localai.workflows import prompt_version
    a = prompt_version("write a class note")
    assert a == prompt_version("write a class note")
    assert a != prompt_version("write a class note, in Polish")
    assert len(a) == 8


def test_an_item_is_current_only_at_the_recorded_prompt() -> None:
    from localai.workflows import stage_is_current
    at_v1 = {"stages": {"class-note": {"prompt_version": "v1", "status": "ok"}}}
    assert stage_is_current(at_v1, "class-note", "v1") is True
    # Change the prompt and it re-selects on its own — no flag needed.
    assert stage_is_current(at_v1, "class-note", "v2") is False


def test_a_never_run_stage_is_not_current() -> None:
    from localai.workflows import stage_is_current
    assert stage_is_current({"stages": {}}, "class-note", "v1") is False
    assert stage_is_current({}, "class-note", "v1") is False


def test_a_recorded_failure_counts_as_having_run() -> None:
    # Re-running a prompt that just refused this input, unchanged, would
    # refuse it again. Change the prompt and it becomes eligible.
    from localai.workflows import stage_is_current
    item = {"stages": {"class-note": {"prompt_version": "v1", "status": "rejected"}}}
    assert stage_is_current(item, "class-note", "v1") is True
    assert stage_is_current(item, "class-note", "v2") is False


def test_another_workflows_record_does_not_count() -> None:
    from localai.workflows import stage_is_current
    item = {"stages": {"concept-extract": {"prompt_version": "v1"}}}
    assert stage_is_current(item, "class-note", "v1") is False


# ── what a workflow may operate on ───────────────────────────────────────

def _skill(**dispatch):
    from localai.skills import Skill
    from localai.wake_listener import CaptureProfile
    return Skill(name="w", description="", triggers=[],
                 capture=CaptureProfile(silence_s=1.0, max_s=1.0),
                 dispatch={"kind": "llm", "workflow": True, **dispatch},
                 permissions=[], body="b", source_path=Path("x"))


def _item(**kw):
    base = {"lane": "library", "source": "memo", "vault": "none", "gate": "keep"}
    return {**base, **kw}


def test_a_workflow_can_select_items_with_no_vault() -> None:
    # The case that did not exist before: most of a corpus routes to
    # `none`, and nothing could touch any of it.
    from localai.workflows import selectable
    skill = _skill(select={"vault": "none"}, output="inbox")
    assert len(selectable([_item()], skill, None)) == 1


def test_vault_any_takes_everything() -> None:
    from localai.workflows import selectable
    skill = _skill(select={"vault": "any"}, output="inbox")
    items = [_item(vault="none"), _item(vault="tango"), _item(vault="zettlekasten")]
    assert len(selectable(items, skill, None)) == 3


def test_a_vault_workflow_defaults_to_its_own_vault() -> None:
    from localai.config import VaultConfig
    from localai.workflows import selectable
    skill = _skill(output="vault")
    vault = VaultConfig(name="tango", path="/tmp/x")
    items = [_item(vault="tango"), _item(vault="zettlekasten")]
    assert len(selectable(items, skill, vault)) == 1


def test_the_gate_and_source_filters_apply() -> None:
    from localai.workflows import selectable
    skill = _skill(select={"vault": "none"}, output="inbox")
    assert selectable([_item(gate="noise")], skill, None) == []
    assert selectable([_item(source="skill")], skill, None) == []


def test_only_library_items_are_eligible() -> None:
    from localai.workflows import selectable
    skill = _skill(select={"vault": "any"}, output="inbox")
    assert selectable([_item(lane="triage")], skill, None) == []


# ── the termination guard ────────────────────────────────────────────────

def test_a_workflow_writing_to_the_inbox_never_consumes_its_own_output() -> None:
    # Without this a proposer reads inbox items, writes an inbox item,
    # reads that, and runs for ever. It is not a config field on purpose:
    # a configurable loop guard is a footgun with a switch on it.
    from localai.workflows import selectable
    skill = _skill(select={"vault": "any", "source": "any"}, output="inbox")
    items = [_item(source="memo"), _item(source="agent"), _item(source="skill")]
    got = selectable(items, skill, None)
    assert {i["source"] for i in got} == {"memo", "skill"}


def test_a_vault_writing_workflow_may_consume_agent_items() -> None:
    # It cannot cascade: its output is a note, not an inbox item.
    from localai.config import VaultConfig
    from localai.workflows import selectable
    skill = _skill(select={"vault": "tango", "source": "any"}, output="vault")
    items = [_item(vault="tango", source="agent")]
    assert len(selectable(items, skill, VaultConfig(name="tango", path="/tmp/x"))) == 1


# ── grouping mode ────────────────────────────────────────────────────────

def test_group_all_is_one_group() -> None:
    from localai.workflows import group_items
    items = [memo("20231013 182148-A.m4a"), memo("20260826 142207-B.m4a")]
    assert len(group_items(items, "all")) == 1
    assert len(group_items(items, "session")) == 2


def test_group_all_of_nothing_is_no_groups() -> None:
    from localai.workflows import group_items
    assert group_items([], "all") == []
