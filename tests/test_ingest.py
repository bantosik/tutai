"""The transcript ingest stage.

Everything here is the pass loop, not the network: `post` is stubbed, so
these pin the discipline that makes a scan-based consumer safe to run on
a timer — ledger only after the write lands, a lock that turns an
overlapping fire into a no-op, a cap that logs what it deferred, and a
server fault that stops the pass instead of burning the backlog.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path

import pytest

from localai import ingest


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    src = tmp_path / "transcripts"
    src.mkdir()
    ledger = tmp_path / "ingested.txt"
    posted: list[str] = []

    def fake_post(client, record, name):
        posted.append(name)
        return {"id": f"id-{name}", "duplicate": False}

    monkeypatch.setattr(ingest, "post", fake_post)
    monkeypatch.setattr(ingest, "_failed", False)
    return argparse.Namespace(
        src=str(src), ledger=str(ledger), server="http://127.0.0.1:8765",
        max_files=50, dry_run=False,
    ), src, ledger, posted


def write(src: Path, name: str, text: str = "some words") -> None:
    (src / f"{name}.json").write_text(
        json.dumps({"schema": 1, "source": f"{name}.m4a", "text": text,
                    "language": "pl", "duration_seconds": 1.0}),
        encoding="utf-8",
    )


# ── the happy pass ───────────────────────────────────────────────────────

def test_ingests_everything_new_and_ledgers_it(env) -> None:
    args, src, ledger, posted = env
    write(src, "a")
    write(src, "b")
    ingest.run(args)
    assert posted == ["a.json", "b.json"]
    assert ledger.read_text().split() == ["a.json", "b.json"]


def test_a_second_pass_does_nothing(env) -> None:
    args, src, ledger, posted = env
    write(src, "a")
    ingest.run(args)
    ingest.run(args)
    assert posted == ["a.json"]


def test_scan_is_ordered_by_name_not_mtime(env) -> None:
    # Names start with the recording timestamp; mtimes reflect when the
    # transcriber got to them, which is a different order.
    args, src, ledger, posted = env
    write(src, "20260101 090000")
    write(src, "20250101 090000")
    os.utime(src / "20250101 090000.json", (0, 0))  # oldest name, newest mtime
    ingest.run(args)
    assert posted == ["20250101 090000.json", "20260101 090000.json"]


def test_dry_run_touches_neither_server_nor_ledger(env) -> None:
    args, src, ledger, posted = env
    write(src, "a")
    args.dry_run = True
    ingest.run(args)
    assert posted == []
    assert not ledger.read_text().strip()


# ── the discipline ───────────────────────────────────────────────────────

def test_backlog_is_capped_and_the_remainder_is_logged(env, capsys) -> None:
    args, src, ledger, posted = env
    for n in range(5):
        write(src, f"f{n}")
    args.max_files = 2
    ingest.run(args)
    assert len(posted) == 2
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    capped = [e for e in events if e["event"] == "backlog_capped"]
    assert capped and capped[0]["deferred"] == 3


def test_an_overlapping_pass_is_a_no_op(env, monkeypatch) -> None:
    # The lock is what makes this safe to put on a timer next to a stage
    # that can outrun its own interval.
    args, src, ledger, posted = env
    write(src, "a")
    holder = os.fdopen(os.open(ledger, os.O_RDWR | os.O_CREAT, 0o600), "r+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        ingest.run(args)
    finally:
        holder.close()
    assert posted == []


def test_a_server_fault_abandons_the_pass_without_ledgering(env, monkeypatch) -> None:
    # Without this, a server that is simply down walks the whole backlog
    # and buries one real cause under a hundred symptoms.
    args, src, ledger, posted = env
    for n in range(5):
        write(src, f"f{n}")

    def boom(client, record, name):
        raise ingest.Abandon("server unreachable")

    monkeypatch.setattr(ingest, "post", boom)
    with pytest.raises(ingest.Abandon):
        ingest.run(args)
    assert not ledger.read_text().strip()


def test_a_rejected_record_is_skipped_not_ledgered(env, monkeypatch) -> None:
    args, src, ledger, posted = env
    write(src, "good")
    write(src, "bad")

    def selective(client, record, name):
        if name == "bad.json":
            raise ValueError("rejected 422")
        posted.append(name)
        return {"id": "x", "duplicate": False}

    monkeypatch.setattr(ingest, "post", selective)
    ingest.run(args)
    assert posted == ["good.json"]
    # bad.json stays eligible: a file that gets fixed is picked up later.
    assert ledger.read_text().split() == ["good.json"]


# ── malformed input ──────────────────────────────────────────────────────

def test_unreadable_and_empty_files_are_reported_and_left_eligible(env, capsys) -> None:
    args, src, ledger, posted = env
    (src / "torn.json").write_text('{"text": "half', encoding="utf-8")
    write(src, "empty", text="   ")
    write(src, "fine")
    ingest.run(args)
    assert posted == ["fine.json"]
    assert ledger.read_text().split() == ["fine.json"]
    events = {json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()}
    assert {"unreadable", "skipped_empty"} <= events


def test_non_json_files_are_ignored_entirely(env) -> None:
    args, src, ledger, posted = env
    (src / "notes.txt").write_text("hello", encoding="utf-8")
    (src / ".hidden.json").write_text("{}", encoding="utf-8")
    write(src, "real")
    ingest.run(args)
    assert posted == ["real.json"]


def test_a_quiet_pass_writes_nothing(env, capsys) -> None:
    args, src, ledger, posted = env
    ingest.run(args)
    assert capsys.readouterr().err == ""


def test_missing_source_directory_abandons(env) -> None:
    args, src, ledger, posted = env
    args.src = str(Path(args.src) / "nope")
    with pytest.raises(ingest.Abandon):
        ingest.run(args)


# ── the request body ─────────────────────────────────────────────────────

def test_meta_carries_the_provenance_the_transcript_had(env) -> None:
    args, src, ledger, posted = env
    write(src, "a")
    body = ingest.request_body(json.loads((src / "a.json").read_text()))
    assert body["source"] == "memo"
    assert body["skill"] == "voice-memo"
    assert body["text"] == "some words"
    # No hash in the payload: the server derives identity from the text, so
    # a second caller cannot disagree about what an item's key is.
    assert "content_hash" not in body
    assert body["meta"] == {"source": "a.m4a", "language": "pl",
                            "duration_seconds": 1.0}


def test_body_trims_whitespace_the_transcriber_leaves(env) -> None:
    # whisper output starts with a leading space; hashing it unstripped
    # would key the same content differently depending on the model.
    assert ingest.request_body({"text": "  hello  "})["text"] == "hello"
