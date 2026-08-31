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
