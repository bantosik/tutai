"""Workflow grouping and the recording-time question it turns on.

The unit of work here is a class, not a recording: an evening produces a
burst of memos, each a separate point from one lesson, and one note (or
one proposal) per memo is the wrong shape. Grouping is therefore only as
good as the timestamp it groups on, which is what most of this pins.
"""

from __future__ import annotations

from pathlib import Path

from localai.config import AppConfig
from localai.inbox import InboxStore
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
    return Skill(name="w", description="d", triggers=[],
                 capture=CaptureProfile(silence_s=1.0, max_s=1.0),
                 dispatch={"kind": "llm", "workflow": True, **dispatch},
                 permissions=[], body="b", source_path=Path("x"))


def _item(**kw):
    base = {"lane": "library", "source": "memo", "vault": "none", "gate": "keep"}
    return {**base, **kw}


def _proposed(workflow="w", **kw):
    return _item(proposals={workflow: {"proposed": True}}, **kw)


# ── proposing: structural filters only, never the vault ──────────────────

def test_proposals_are_not_gated_on_which_vault_an_item_was_routed_to() -> None:
    # The correction this design turns on. Which vault a *different*
    # classifier picked must not decide what may even be considered here,
    # or the vault is back at the top deciding everything downstream.
    from localai.workflows import proposable
    skill = _skill(output="vault")
    items = [_item(vault="none"), _item(vault="tango"), _item(vault="zettlekasten")]
    assert len(proposable(items, skill)) == 3


def test_the_gate_and_source_filters_still_apply_to_proposals() -> None:
    from localai.workflows import proposable
    skill = _skill(output="vault")
    assert proposable([_item(gate="noise")], skill) == []
    assert proposable([_item(source="skill")], skill) == []


def test_only_library_items_are_proposable() -> None:
    from localai.workflows import proposable
    assert proposable([_item(lane="triage")], _skill(output="vault")) == []


def test_a_workflow_writing_to_the_inbox_is_never_offered_its_own_output() -> None:
    # Without this a proposer reads inbox items, writes an inbox item,
    # reads that, and runs for ever. Not a config field on purpose: a
    # configurable loop guard is a footgun with a switch on it.
    from localai.workflows import proposable
    skill = _skill(select={"source": "any"}, output="inbox")
    items = [_item(source="memo"), _item(source="agent"), _item(source="skill")]
    assert {i["source"] for i in proposable(items, skill)} == {"memo", "skill"}


def test_a_vault_writing_workflow_may_be_offered_agent_items() -> None:
    # It cannot cascade: its output is a note, not an inbox item.
    from localai.workflows import proposable
    skill = _skill(select={"source": "any"}, output="vault")
    assert len(proposable([_item(source="agent")], skill)) == 1


# ── running: on what was proposed ────────────────────────────────────────

def test_a_workflow_runs_on_what_it_was_proposed_for() -> None:
    from localai.workflows import selectable
    skill = _skill(output="vault")
    items = [_proposed(), _item()]
    assert len(selectable(items, skill, None)) == 1


def test_a_declined_proposal_does_not_run() -> None:
    from localai.workflows import selectable
    skill = _skill(output="vault")
    declined = _item(proposals={"w": {"proposed": False}})
    assert selectable([declined], skill, None) == []


def test_an_unproposed_item_does_not_run() -> None:
    # Nothing runs because it *could*; it runs because it was offered and
    # the offer was taken.
    from localai.workflows import selectable
    assert selectable([_item()], _skill(output="vault"), None) == []


def test_another_workflows_proposal_does_not_count() -> None:
    from localai.workflows import selectable
    item = _item(proposals={"other": {"proposed": True}})
    assert selectable([item], _skill(output="vault"), None) == []


def test_a_corpus_workflow_selects_by_its_own_filter_not_by_proposals() -> None:
    # propose-vault asks what the whole homeless corpus is missing, which
    # is not a question any single memo can be asked — so it is not
    # offered per item, and falls back to its declared filter.
    from localai.workflows import selectable
    skill = _skill(propose=False, select={"vault": "none"}, output="inbox")
    items = [_item(vault="none"), _item(vault="tango")]
    got = selectable(items, skill, None)
    assert len(got) == 1 and got[0]["vault"] == "none"


def test_proposal_version_tracks_the_description_not_the_body() -> None:
    # Editing a workflow's prompt does not change whether it applies to an
    # item; editing what it says it is, does.
    from localai.skills import Skill
    from localai.wake_listener import CaptureProfile
    from localai.workflows import proposal_version

    def mk(desc: str, body: str) -> Skill:
        return Skill(name="w", description=desc, triggers=[],
                     capture=CaptureProfile(silence_s=1.0, max_s=1.0),
                     dispatch={"kind": "llm", "workflow": True},
                     permissions=[], body=body, source_path=Path("x"))

    assert proposal_version(mk("d", "body A")) == proposal_version(mk("d", "body B"))
    assert proposal_version(mk("d", "b")) != proposal_version(mk("different", "b"))


# ── grouping mode ────────────────────────────────────────────────────────

def test_group_all_is_one_group() -> None:
    from localai.workflows import group_items
    items = [memo("20231013 182148-A.m4a"), memo("20260826 142207-B.m4a")]
    assert len(group_items(items, "all")) == 1
    assert len(group_items(items, "session")) == 2


def test_group_all_of_nothing_is_no_groups() -> None:
    from localai.workflows import group_items
    assert group_items([], "all") == []


# ── grouping modes and generated paths ───────────────────────────────────

def test_group_item_is_one_per_item() -> None:
    # An idea is standalone: two recorded minutes apart are two ideas,
    # not one lesson.
    from localai.workflows import group_items
    items = [memo("20240126 221952-A.m4a"), memo("20240126 222105-B.m4a")]
    assert len(group_items(items, "item")) == 2
    assert len(group_items(items, "session")) == 1


def test_slugify_folds_polish_diacritics() -> None:
    # The filename has to be typeable and to match the vault's existing
    # names, which are ASCII.
    from localai.workflows import slugify
    assert slugify("Pętle sprzężenia zwrotnego") == "petle-sprzezenia-zwrotnego"
    assert slugify("Żółć, ćma i łąka!") == "zolc-cma-i-laka"


def test_slugify_never_returns_empty() -> None:
    from localai.workflows import slugify
    assert slugify("!!!") == "note"
    assert slugify("") == "note"


def test_title_comes_from_a_heading_or_frontmatter() -> None:
    from localai.workflows import title_of
    assert title_of("# Rejestry\n\ntekst") == "Rejestry"
    assert title_of('---\ntitle: "Nowa odsłona"\n---\n') == "Nowa odsłona"


def test_no_title_is_reported_rather_than_guessed() -> None:
    # Writing a file called note.md and hoping is how a vault fills with
    # files nobody can find.
    from localai.workflows import title_of
    assert title_of("just a paragraph with no heading") == ""


# ── only_item: what a click in the inbox means ───────────────────────────
#
# The click narrows a pass to one group. It must never widen one: the
# proposal is the authorisation, and a surface that can run an unproposed
# workflow is a surface where the proposal was decoration.


def _memo(ident, when, **kw):
    item = {"id": ident, "lane": "library", "source": "memo", "gate": "keep",
            "meta": {"source": when}, "response": "x",
            "proposals": {"w": {"proposed": True, "version": "v"}}}
    item.update(kw)
    return item


def test_a_click_runs_the_group_not_just_the_item(monkeypatch, tmp_path):
    """Clicking one memo from a tango class produces the note for the
    class, because `group:` is what the workflow declares it operates on."""
    from localai import workflows

    skill = _skill(select={"vault": "any"}, group="session", output="inbox")
    skill.name, skill.body, skill.vault = "w", "body", None
    items = [_memo("a", "20231013 190000"), _memo("b", "20231013 191200"),
             _memo("c", "20231120 190000")]

    seen = []
    monkeypatch.setattr(workflows, "selectable", lambda *a, **k: items)
    monkeypatch.setattr(workflows, "_llm", lambda *a, **k: "# T\n\nbody")
    monkeypatch.setattr(workflows, "render_vaults", lambda c: "")

    store = InboxStore(tmp_path)
    monkeypatch.setattr(store, "record_stage", lambda *a, **k: seen.append(k))
    written = workflows.run_workflow(AppConfig(), store, None, skill,
                                     dry_run=False, limit=9, only_item="a")
    assert written == 1
    # Two memos twelve minutes apart are one session; November is not.
    assert len(seen) == 2


def test_a_click_cannot_run_a_workflow_that_was_not_proposed(monkeypatch, tmp_path, capsys):
    """Refused and said so. Silently writing nothing would be
    indistinguishable from a pass with nothing to do — and the difference
    matters, because one of them means the offers are decoration."""
    from localai import workflows

    skill = _skill(select={"vault": "any"}, group="session", output="inbox")
    skill.name, skill.body, skill.vault = "w", "body", None
    monkeypatch.setattr(workflows, "selectable", lambda *a, **k: [_memo("a", "20231013 190000")])
    called = []
    monkeypatch.setattr(workflows, "_llm", lambda *a, **k: called.append(1) or "x")

    written = workflows.run_workflow(AppConfig(), InboxStore(tmp_path), None, skill,
                                     dry_run=False, limit=9, only_item="not-selected")
    assert written == 0
    assert called == [], "an unselectable item must not reach the model"
    assert "not_selectable" in capsys.readouterr().err


# ── append: text the vault wants in the note but must not pay to write ───

def _run(monkeypatch, tmp_path, skill, items, **kw):
    from localai import workflows

    seen = {}
    monkeypatch.setattr(workflows, "selectable", lambda *a, **k: items)
    monkeypatch.setattr(workflows, "proposable", lambda *a, **k: items)
    monkeypatch.setattr(workflows, "render_vaults", lambda c: "")

    def llm(config, sk, prompt):
        seen["prompt"] = prompt
        return seen.get("reply", "# T\n\nbody")

    monkeypatch.setattr(workflows, "_llm", llm)
    store = InboxStore(tmp_path)
    def add(**k):
        seen["written"] = k
        return {"id": "p1"}

    monkeypatch.setattr(store, "add", add)
    monkeypatch.setattr(store, "record_stage",
                        lambda item_id, **k: seen.__setitem__("stage", k))
    seen["n"] = workflows.run_workflow(AppConfig(), store, None, skill,
                                       dry_run=False, limit=9, **kw)
    return seen


def _wf(**dispatch):
    dispatch.setdefault("output", "inbox")
    skill = _skill(select={"vault": "any"}, group="item", **dispatch)
    skill.name, skill.body, skill.vault = "w", "PROMPT {memos}", None
    return skill


def test_the_appendix_is_added_after_generation_not_asked_for(monkeypatch, tmp_path):
    """Having the model emit the raw transcript cost 10 of one run's
    11m44s and came back subtly different from the source — which is
    disqualifying for a section that exists to be the faithful record."""
    skill = _wf(append="---\n## Sources\n\n{memos}\n")
    seen = _run(monkeypatch, tmp_path, skill, [_memo("a", "20231013 190000")])

    body = seen["written"]["response"]
    assert body.startswith("# T\n\nbody")
    assert body.endswith("## Sources\n\n### 20231013 190000\n\nx")
    # And the model was never told to produce it.
    assert "## Sources" not in seen["prompt"]


def test_a_workflow_without_append_is_unchanged(monkeypatch, tmp_path):
    seen = _run(monkeypatch, tmp_path, _wf(), [_memo("a", "20231013 190000")])
    assert seen["written"]["response"] == "# T\n\nbody"


def test_reject_judges_the_model_not_the_source(monkeypatch, tmp_path):
    """`reject` is a judgement on what the model produced. Running it over
    the appended transcript would refuse a good note for its input."""
    skill = _wf(append="{memos}", reject=["ZZZ"])
    item = _memo("a", "20231013 190000")
    item["response"] = "ZZZ in the source transcript"
    seen = _run(monkeypatch, tmp_path, skill, [item])
    assert seen["n"] == 1
    assert seen["stage"]["status"] == "ok"


# ── override: a person overruling the classifier ─────────────────────────

def test_override_relaxes_the_proposal_and_records_that_it_did(monkeypatch, tmp_path):
    from localai import workflows

    item = _memo("a", "20231013 190000")
    item["proposals"] = {"w": {"proposed": False, "version": "v"}}
    # selectable would drop it; proposable (structural only) keeps it.
    monkeypatch.setattr(workflows, "selectable", lambda *a, **k: [])
    seen = _run(monkeypatch, tmp_path, _wf(), [item], only_item="a", override=True)
    assert seen["n"] == 1
    assert seen["stage"]["detail"] == "run by hand"


def test_override_does_not_relax_the_loop_guard(tmp_path):
    """A workflow writing to the inbox may never consume an `agent` item,
    whoever asked. `proposable` is what override falls back to, so the
    guard has to live there — and it does."""
    from localai.workflows import proposable

    skill = _wf()
    agent = _memo("a", "20231013 190000", source="agent")
    assert proposable([agent], skill) == []


# ── a voice skill run on an inbox item ───────────────────────────────────

def test_the_item_fills_the_slot_the_skill_names(monkeypatch, tmp_path):
    """Which slot differs per skill and guessing gets one of them wrong:
    key-points reads its material from {clipboard} and treats
    {transcript} as the command, name-concept reads the description
    straight out of {transcript}."""
    from localai.workflows import item_slots

    skill = _skill(inputs=["transcript", "clipboard"], item_as="clipboard")
    assert item_slots(skill, [{"response": "the memo"}]) == {
        "clipboard": "the memo", "transcript": ""}

    skill = _skill(inputs=["transcript", "clipboard"], item_as="transcript")
    assert item_slots(skill, [{"response": "the memo"}]) == {
        "clipboard": "", "transcript": "the memo"}


def test_a_workflow_that_names_no_slot_is_untouched(monkeypatch):
    from localai.workflows import item_slots

    assert item_slots(_skill(inputs=["transcript"]), [{"response": "x"}]) == {}


def test_an_empty_slot_beats_a_literal_placeholder(monkeypatch, tmp_path):
    """An unknown placeholder is deliberately left visible, so a skill's
    own inputs have to be emptied explicitly — otherwise the model is
    handed the literal text `{clipboard}`."""
    skill = _wf(item_as="clipboard")
    skill.dispatch["inputs"] = ["transcript", "clipboard"]
    skill.body = "CMD: {transcript}\nTEXT: {clipboard}\nUNKNOWN: {teacher}"
    item = _memo("a", "20231013 190000")
    item["response"] = "memo text"
    seen = _run(monkeypatch, tmp_path, skill, [item])
    assert seen["prompt"] == "CMD: \nTEXT: memo text\nUNKNOWN: {teacher}"


def test_a_skill_with_no_workflow_sink_writes_to_the_inbox(monkeypatch, tmp_path):
    """A built-in declares `clipboard+notification` for its voice path.
    Neither exists here — no clipboard to write to, nobody to notify."""
    skill = _wf(item_as="clipboard", output="clipboard+notification", lane="library")
    skill.dispatch["inputs"] = ["clipboard"]
    seen = _run(monkeypatch, tmp_path, skill, [_memo("a", "20231013 190000")])
    assert seen["written"]["lane"] == "library"
    assert seen["written"]["source"] == "agent"


def test_a_proposal_still_defaults_to_the_triage_lane(monkeypatch, tmp_path):
    """`propose-vault` produces an open decision. Durable output landing
    in `triage` would rebuild the bug the lanes split fixed."""
    seen = _run(monkeypatch, tmp_path, _wf(), [_memo("a", "20231013 190000")])
    assert seen["written"]["lane"] == "triage"


def test_backend_is_a_route_not_always_a_model_id() -> None:
    """Reading it as a model id sent the literal string "haiku" to oMLX,
    which answered 404, and recorded `model: haiku` on the item."""
    from localai.workflows import model_for

    config = AppConfig()
    assert model_for(config, _skill(**{})) == config.models.llm_remote_model

    for backend, expected in (
        ("haiku", config.models.llm_haiku_model),
        ("gemma", config.models.llm_intent_fast_model),
        ("default", config.models.llm_remote_model),
        ("Some-Local-Model-4bit", "Some-Local-Model-4bit"),
    ):
        skill = _skill()
        skill.backend = backend
        assert model_for(config, skill) == expected, backend
