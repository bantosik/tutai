"""Inbox lanes and the read/actioned split.

The store used to answer two questions with one `status` field: "have I
seen this" and "is something waiting on me". These tests pin the split —
`lane` for position in the machine, `read` for seen-ness — and pin the
derivation that lets a journal written before lanes existed keep reading
correctly, since that journal is append-only and was never migrated.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from localai.inbox import VALID_LANES, InboxStore


def _store(tmp_path: Path) -> InboxStore:
    return InboxStore(tmp_path)


def _add(store: InboxStore, **kw) -> dict:
    base = dict(skill="en-flashcard", snippet="s", transcript="t", response="r")
    return store.add(**{**base, **kw})


# ── add ──────────────────────────────────────────────────────────────────

def test_add_defaults_to_library_and_unread(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item = _add(store)
    assert item["lane"] == "library"
    assert item["read"] is False
    assert "status" not in item  # the pre-lane field is no longer written


def test_add_accepts_an_explicit_lane(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert _add(store, lane="triage")["lane"] == "triage"


def test_add_rejects_an_unknown_lane(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="unknown lane"):
        _add(store, lane="inbox")


# ── update ───────────────────────────────────────────────────────────────

def test_update_moves_lane_and_marks_read(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.update(item_id, lane="triage", read=True)
    got = store.items()[0]
    assert (got["lane"], got["read"]) == ("triage", True)


def test_update_rejects_unknown_lane_without_writing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.update(item_id, lane="somewhere") is False
    assert store.items()[0]["lane"] == "library"


def test_update_rejects_non_boolean_read(tmp_path: Path) -> None:
    # A truthy string would otherwise be stored and render as read, which
    # is exactly the kind of silent coercion the split exists to avoid.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.update(item_id, read="yes") is False
    assert store.items()[0]["read"] is False


def test_read_toggles_back(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.update(item_id, read=True)
    store.update(item_id, read=False)
    assert store.items()[0]["read"] is False


# ── legacy journals ──────────────────────────────────────────────────────

def _write_legacy(tmp_path: Path, *records: dict) -> InboxStore:
    """A journal in the pre-lane shape: `status`, no `lane`, no `read`."""
    path = tmp_path / "inbox.jsonl"
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )
    return _store(tmp_path)


@pytest.mark.parametrize(
    "status,expected_read",
    [("new", False), ("done", True), ("archived", True)],
)
def test_legacy_status_derives_library_lane(
    tmp_path: Path, status: str, expected_read: bool
) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "en-flashcard", "response": "r", "status": status},
    )
    item = store.items()[0]
    # Everything the pre-lane inbox held was durable skill output, so
    # every legacy status lands in `library` — only read-ness varies.
    assert item["lane"] == "library"
    assert item["read"] is expected_read
    assert item["status"] == status  # original value preserved, not rewritten


def test_derivation_does_not_write_to_the_journal(tmp_path: Path) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "s", "response": "r", "status": "new"},
    )
    before = (tmp_path / "inbox.jsonl").read_text(encoding="utf-8")
    store.items()
    store.items()
    assert (tmp_path / "inbox.jsonl").read_text(encoding="utf-8") == before


def test_explicit_read_wins_over_legacy_status(tmp_path: Path) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "s", "response": "r", "status": "done"},
        {"op": "update", "id": "abc", "ts": "2026-08-31T10:00:00+00:00",
         "read": False},
    )
    assert store.items()[0]["read"] is False


def test_legacy_item_can_be_moved_into_a_lane(tmp_path: Path) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "s", "response": "r", "status": "new"},
    )
    assert store.update("abc", lane="triage")
    assert store.items()[0]["lane"] == "triage"


# ── vocabulary ───────────────────────────────────────────────────────────

def test_lane_vocabulary_is_the_committed_set(tmp_path: Path) -> None:
    # Renaming a lane means migrating an append-only journal, so the
    # vocabulary is pinned here rather than left to drift.
    assert VALID_LANES == (
        "library", "triage", "running", "review", "done", "failed", "lapsed",
    )
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    for lane in VALID_LANES:
        assert store.update(item_id, lane=lane), lane


# ── the rest of the journal still behaves ────────────────────────────────

def test_delete_and_export_stamp_survive_the_new_fields(tmp_path: Path) -> None:
    store = _store(tmp_path)
    keep, drop = _add(store)["id"], _add(store)["id"]
    assert store.mark_exported([keep]) == 1
    assert store.delete(drop)
    items = store.items()
    assert [i["id"] for i in items] == [keep]
    assert items[0]["exported"]
    assert items[0]["lane"] == "library"


# ── content identity ─────────────────────────────────────────────────────

def test_content_hash_and_source_are_stored(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item = _add(store, source="memo", content_hash="deadbeef",
                meta={"source": "a.m4a", "language": "pl"})
    assert item["source"] == "memo"
    assert item["content_hash"] == "deadbeef"
    assert item["meta"]["language"] == "pl"


def test_find_by_content_hash(tmp_path: Path) -> None:
    store = _store(tmp_path)
    wanted = _add(store, content_hash="aaa")["id"]
    _add(store, content_hash="bbb")
    found = store.find_by_content_hash("aaa")
    assert found is not None and found["id"] == wanted
    assert store.find_by_content_hash("ccc") is None


def test_add_rejects_an_unknown_source(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="unknown source"):
        _add(store, source="telepathy")


def test_source_defaults_to_skill_for_legacy_items(tmp_path: Path) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "en-flashcard", "response": "r", "status": "new"},
    )
    assert store.items()[0]["source"] == "skill"


def test_absent_hash_and_meta_are_not_written(tmp_path: Path) -> None:
    # Items that have no content identity should not carry empty keys that
    # later code could mistake for "hashed, but to nothing".
    store = _store(tmp_path)
    item = _add(store)
    assert "content_hash" not in item
    assert "meta" not in item


# ── stage records: what has already been done to an item ─────────────────

def test_a_stage_record_says_what_ran_and_what_it_produced(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.record_stage(item_id, stage="class-note", status="ok",
                              prompt_version="a1b2c3d4", model="qwen",
                              output="tango:class/2023-10-13.md", run="r1")
    rec = store.items()[0]["stages"]["class-note"]
    assert rec["status"] == "ok"
    assert rec["prompt_version"] == "a1b2c3d4"
    assert rec["output"] == "tango:class/2023-10-13.md"
    assert rec["ts"]


def test_a_stage_does_not_move_the_item_out_of_its_lane(tmp_path: Path) -> None:
    # The bug this exists to prevent: marking a memo `done` because a
    # workflow consumed it took 22 memos out of the searchable library. A
    # memo that became a class note is still a memo.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_stage(item_id, stage="class-note", status="ok")
    assert store.items()[0]["lane"] == "library"


def test_failures_are_recorded_too(tmp_path: Path) -> None:
    # "class-note tried this and refused it" is a different state from
    # "class-note has not looked at this", and only the first says a
    # prompt needs work.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_stage(item_id, stage="class-note", status="rejected",
                       detail="reject pattern [Ѐ-ӿ]")
    rec = store.items()[0]["stages"]["class-note"]
    assert rec["status"] == "rejected"
    assert "Ѐ-ӿ" in rec["detail"]


def test_rerunning_a_stage_replaces_its_entry(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_stage(item_id, stage="class-note", status="rejected")
    store.record_stage(item_id, stage="class-note", status="ok", prompt_version="v2")
    stages = store.items()[0]["stages"]
    assert stages["class-note"]["status"] == "ok"
    assert stages["class-note"]["prompt_version"] == "v2"
    # Every attempt is still in the journal behind the folded view.
    raw = (tmp_path / "inbox.jsonl").read_text()
    assert raw.count('"op": "stage"') == 2


def test_stages_from_different_workflows_coexist(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_stage(item_id, stage="class-note", status="ok")
    store.record_stage(item_id, stage="concept-extract", status="ok")
    assert sorted(store.items()[0]["stages"]) == ["class-note", "concept-extract"]


def test_an_unknown_status_is_refused(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.record_stage(item_id, stage="class-note", status="maybe") is False
    assert store.items()[0]["stages"] == {}


def test_a_stage_on_an_unknown_item_is_refused(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.record_stage("nope", stage="class-note", status="ok") is False


def test_items_without_stages_read_as_empty(tmp_path: Path) -> None:
    store = _write_legacy(
        tmp_path,
        {"op": "add", "id": "abc", "ts": "2026-07-22T10:00:00+00:00",
         "skill": "s", "response": "r", "status": "new"},
    )
    assert store.items()[0]["stages"] == {}


def test_derived_from_records_what_an_item_was_made_of(tmp_path: Path) -> None:
    store = _store(tmp_path)
    a, b = _add(store)["id"], _add(store)["id"]
    proposal = store.add(skill="propose-vault", snippet="", transcript="",
                         response="## Proposed", source="agent", lane="triage",
                         derived_from=[a, b])
    assert proposal["derived_from"] == [a, b]
    assert proposal["lane"] == "triage"
    assert store.items()[0]["derived_from"] == [a, b]


def test_items_with_no_derivation_read_as_an_empty_list(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _add(store)
    assert store.items()[0]["derived_from"] == []


# ── proposals: offers, never actions ─────────────────────────────────────

def test_a_proposal_records_that_a_workflow_applies(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    assert store.record_proposal(item_id, workflow="class-note", proposed=True,
                                 vault="tango", version="a1b2c3d4")
    rec = store.items()[0]["proposals"]["class-note"]
    assert rec["proposed"] is True
    assert rec["vault"] == "tango"
    assert rec["version"] == "a1b2c3d4"


def test_a_declined_proposal_is_recorded_too(tmp_path: Path) -> None:
    # Without it every pass re-asks every question it has already answered.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_proposal(item_id, workflow="class-note", proposed=False,
                          version="v1")
    rec = store.items()[0]["proposals"]["class-note"]
    assert rec["proposed"] is False
    assert rec["version"] == "v1"


def test_a_proposal_runs_nothing_and_moves_nothing(tmp_path: Path) -> None:
    # An offer, not an action. Nothing happens because a proposal exists.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_proposal(item_id, workflow="class-note", proposed=True)
    item = store.items()[0]
    assert item["lane"] == "library"
    assert item["stages"] == {}


def test_proposals_from_several_workflows_coexist(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_proposal(item_id, workflow="class-note", proposed=True)
    store.record_proposal(item_id, workflow="save-quote", proposed=False)
    props = store.items()[0]["proposals"]
    assert props["class-note"]["proposed"] is True
    assert props["save-quote"]["proposed"] is False


def test_re_proposing_replaces_the_answer(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_proposal(item_id, workflow="class-note", proposed=False, version="v1")
    store.record_proposal(item_id, workflow="class-note", proposed=True, version="v2")
    rec = store.items()[0]["proposals"]["class-note"]
    assert rec["proposed"] is True and rec["version"] == "v2"
    assert (tmp_path / "inbox.jsonl").read_text().count('"op": "propose"') == 2


def test_a_proposal_on_an_unknown_item_is_refused(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.record_proposal("nope", workflow="w", proposed=True) is False


def test_items_without_proposals_read_as_empty(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _add(store)
    assert store.items()[0]["proposals"] == {}


def test_a_stage_output_survives_to_be_reused(tmp_path: Path) -> None:
    # A path built from a generated title is not stable across
    # regenerations. The recorded output is what makes a re-run overwrite
    # the note it made before instead of orphaning it.
    store = _store(tmp_path)
    item_id = _add(store)["id"]
    store.record_stage(item_id, stage="idea-note", status="ok",
                       output="zettlekasten:20260825181507-petle.md")
    rec = store.items()[0]["stages"]["idea-note"]
    assert rec["output"].split(":", 1)[1] == "20260825181507-petle.md"


# ── two processes, one journal ───────────────────────────────────────────

_WRITER = """
import sys
from localai.inbox import InboxStore
store = InboxStore(sys.argv[1])
for i in range(30):
    store.add(skill="w" + sys.argv[2], transcript="x" * 9000, snippet="",
              response="y" * 9000)
"""


@pytest.mark.slow
def test_three_processes_share_one_journal(tmp_path):
    """The store stopped having a single writer when `localai-workflow`
    started opening it directly, and scheduling that CLI turned an
    occasional hand-run into a writer firing alongside the server every
    fifteen minutes.

    This pins the arrangement, not the lock. It passes without the flock
    too — a single `write()` to a regular file opened `O_APPEND` is
    atomic on macOS, and eight processes writing 70KB records could not
    be made to tear one. What it catches is a future op that stops being
    one write, or a reader that stops folding what a concurrent writer
    left behind.
    """
    import subprocess
    import sys

    procs = [subprocess.Popen([sys.executable, "-c", _WRITER, str(tmp_path), str(n)])
             for n in range(3)]
    for p in procs:
        assert p.wait(timeout=120) == 0

    raw = (tmp_path / "inbox.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(raw) == 90
    for line in raw:
        json.loads(line)          # a torn line raises here
    assert len(InboxStore(tmp_path).items()) == 90


# ── what a stage cost ────────────────────────────────────────────────────

def test_a_stage_records_what_the_run_cost(tmp_path):
    """The run registry knows the duration and dies with the server
    process. Without it on the item, the difference between a workflow
    that took 8 seconds and one that took 704 is unanswerable an hour
    later — and that spread is the main thing worth knowing."""
    store = InboxStore(tmp_path)
    item = store.add(skill="ingest", transcript="t", snippet="", response="r",
                     source="memo")
    assert store.record_stage(item["id"], stage="key-points", status="ok",
                              seconds=7.7, chars=1373)
    stage = store.items()[0]["stages"]["key-points"]
    assert stage["seconds"] == 7.7
    assert stage["chars"] == 1373


def test_cost_is_optional_and_old_records_keep_working(tmp_path):
    store = InboxStore(tmp_path)
    item = store.add(skill="ingest", transcript="t", snippet="", response="r",
                     source="memo")
    store.record_stage(item["id"], stage="class-note", status="ok")
    stage = store.items()[0]["stages"]["class-note"]
    assert "seconds" not in stage and "chars" not in stage
