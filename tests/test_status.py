"""System status parsers.

The three sources are other people's output formats — launchctl's print
dump, the voice-memo pipeline's JSONL log, and its failure ledger — so
the parsers are pinned against real samples of each. They are pure
functions taking text, the same shape doctor.py uses, so none of this
needs a launchd or a pipeline to run.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from localai.status import (
    parse_agent,
    parse_failures,
    parse_log,
    snapshot,
)

# Trimmed from a real `launchctl print gui/501/com.systizen.vmpipeline`.
LAUNCHCTL = """gui/501/com.systizen.vmpipeline = {
\tactive count = 0
\tpath = /Users/x/Library/LaunchAgents/com.systizen.vmpipeline.plist
\tstate = not running

\tminimum runtime = 10
\truns = 99
\tlast exit code = 0

\trun interval = 900 seconds
}
"""

NOW = datetime(2026, 8, 31, 12, 0, 0, tzinfo=timezone.utc)


# ── launchctl ────────────────────────────────────────────────────────────

def test_parse_agent_reads_the_heartbeat() -> None:
    got = parse_agent(LAUNCHCTL)
    assert got == {"state": "not running", "runs": 99, "last_exit": 0}


def test_parse_agent_none_means_not_loaded() -> None:
    # launchctl exits non-zero for an unknown label; the caller passes
    # None. That is a different condition from loaded-but-never-run.
    assert parse_agent(None) is None
    assert parse_agent("") is None


def test_parse_agent_tolerates_missing_fields() -> None:
    got = parse_agent("gui/501/x = {\n\tstate = running\n}\n")
    assert got == {"state": "running", "runs": None, "last_exit": None}


def test_parse_agent_reads_a_nonzero_exit() -> None:
    got = parse_agent(
        LAUNCHCTL.replace("last exit code = 0", "last exit code = 1")
    )
    assert got is not None
    assert got["last_exit"] == 1


# ── the pipeline log ─────────────────────────────────────────────────────

def _line(**kw) -> str:
    return json.dumps({"ts": "2026-08-31T11:00:00+00:00", "stage": "vmtranscribe", **kw})


def test_info_lines_are_not_problems() -> None:
    text = "\n".join(_line(level="info", event="transcribed", file=f"{n}.m4a")
                     for n in range(5))
    got = parse_log(text, now=NOW)
    assert got["recent"] == []
    assert got["problem_count"] == 0


def test_warn_and_error_lines_surface() -> None:
    text = "\n".join([
        _line(level="info", event="transcribed"),
        _line(level="warn", event="deferred"),
        _line(level="error", event="pass_abandoned", error="oMLX returned 500"),
    ])
    got = parse_log(text, now=NOW)
    assert [e["event"] for e in got["recent"]] == ["deferred", "pass_abandoned"]
    assert got["problem_count"] == 2


def test_last_write_comes_from_the_last_timestamped_line() -> None:
    text = "\n".join([
        _line(level="info", event="copied"),
        json.dumps({"ts": "2026-08-31T11:30:00+00:00", "level": "info", "event": "x"}),
    ])
    got = parse_log(text, now=NOW)
    assert got["last_write"] == "2026-08-31T11:30:00+00:00"
    assert got["last_write_age_s"] == 1800.0


def test_a_line_that_is_not_json_is_itself_a_problem() -> None:
    # The pipeline's tagger promises one JSON object per line, so a line
    # that isn't one means something wrote past it.
    got = parse_log("Traceback (most recent call last):", now=NOW)
    assert got["recent"][0]["event"] == "unparsed"


def test_recent_is_capped_at_keep_and_keeps_the_newest() -> None:
    text = "\n".join(_line(level="error", event=f"e{n}") for n in range(10))
    got = parse_log(text, keep=3, now=NOW)
    assert [e["event"] for e in got["recent"]] == ["e7", "e8", "e9"]
    assert got["problem_count"] == 10  # the count is not capped


def test_empty_log_is_not_an_error() -> None:
    got = parse_log("", now=NOW)
    assert got == {"last_write": None, "last_write_age_s": None,
                   "recent": [], "problem_count": 0}


# ── the failure ledger ───────────────────────────────────────────────────

def test_only_exhausted_attempts_count_as_dead_letter() -> None:
    text = "\n".join([
        json.dumps({"name": "a.m4a", "attempts": 1, "error": "boom"}),
        json.dumps({"name": "b.m4a", "attempts": 3, "error": "moov atom not found"}),
    ])
    got = parse_failures(text)
    assert [d["name"] for d in got] == ["b.m4a"]
    assert got[0]["attempts"] == 3


def test_last_entry_per_name_wins() -> None:
    # Append-only with escalating attempt counts: the same name appears
    # once per attempt, and only the final count decides.
    text = "\n".join(
        json.dumps({"name": "a.m4a", "attempts": n, "error": "boom"})
        for n in (1, 2, 3)
    )
    assert len(parse_failures(text)) == 1


def test_a_torn_line_does_not_hide_the_rest() -> None:
    text = '{"name": "a.m4a", "attempts": 3}\n{"name": "b.m4a", "attem'
    assert [d["name"] for d in parse_failures(text)] == ["a.m4a"]


# ── snapshot ─────────────────────────────────────────────────────────────

class _StubInbox:
    def __init__(self, items):
        self._items = items

    def items(self):
        return self._items


def test_snapshot_counts_lanes_and_unread(monkeypatch) -> None:
    monkeypatch.setattr(
        "localai.status.pipeline_status",
        lambda *a, **k: {"installed": False, "last_exit": None, "dead_letter": []},
    )
    got = snapshot(_StubInbox([
        {"lane": "library", "read": True},
        {"lane": "library", "read": False},
        {"lane": "triage", "read": False},
    ]))
    assert got["inbox"] == {"lanes": {"library": 2, "triage": 1}, "unread": 2,
                            "total": 3, "stages": {}, "offers": {}}


def test_needs_attention_is_triage_or_failure(monkeypatch) -> None:
    def stub(dead=(), last_exit=0):
        monkeypatch.setattr(
            "localai.status.pipeline_status",
            lambda *a, **k: {"installed": True, "last_exit": last_exit,
                             "dead_letter": list(dead)},
        )

    stub()
    assert snapshot(_StubInbox([{"lane": "library", "read": True}]))["needs_attention"] is False
    # An unread library item is not attention — that is the whole point of
    # the read/lane split.
    assert snapshot(_StubInbox([{"lane": "library", "read": False}]))["needs_attention"] is False
    assert snapshot(_StubInbox([{"lane": "triage", "read": True}]))["needs_attention"] is True

    stub(dead=[{"name": "a.m4a"}])
    assert snapshot(_StubInbox([]))["needs_attention"] is True

    stub(last_exit=1)
    assert snapshot(_StubInbox([]))["needs_attention"] is True


def test_snapshot_survives_a_broken_inbox(monkeypatch) -> None:
    # A status page that 500s because one of its three sources is sick is
    # worse than one that reports the other two.
    monkeypatch.setattr(
        "localai.status.pipeline_status",
        lambda *a, **k: {"installed": False, "last_exit": None, "dead_letter": []},
    )

    class Broken:
        def items(self):
            raise OSError("journal unreadable")

    assert snapshot(Broken())["inbox"]["total"] == 0


def test_stage_coverage_is_counted_per_stage_and_status(monkeypatch) -> None:
    # Lane counts cannot answer "what has been done to the library": an
    # item a workflow consumed stays in `library`, because it is still
    # durable content.
    monkeypatch.setattr(
        "localai.status.pipeline_status",
        lambda *a, **k: {"installed": False, "last_exit": None, "dead_letter": []},
    )
    got = snapshot(_StubInbox([
        {"lane": "library", "read": True,
         "stages": {"class-note": {"status": "ok"}}},
        {"lane": "library", "read": True,
         "stages": {"class-note": {"status": "ok"}}},
        {"lane": "library", "read": True,
         "stages": {"class-note": {"status": "rejected"}}},
        {"lane": "library", "read": True},
    ]))
    assert got["inbox"]["stages"] == {"class-note": {"ok": 2, "rejected": 1}}


def test_a_refused_stage_needs_attention(monkeypatch) -> None:
    # A prompt that refused its own output is something only this would
    # ever mention.
    monkeypatch.setattr(
        "localai.status.pipeline_status",
        lambda *a, **k: {"installed": False, "last_exit": None, "dead_letter": []},
    )
    ok = _StubInbox([{"lane": "library", "read": True,
                      "stages": {"class-note": {"status": "ok"}}}])
    bad = _StubInbox([{"lane": "library", "read": True,
                       "stages": {"class-note": {"status": "rejected"}}}])
    assert snapshot(ok)["needs_attention"] is False
    assert snapshot(bad)["needs_attention"] is True


def test_offers_count_only_what_is_still_waiting(monkeypatch) -> None:
    # An offer already taken is history, not work. Counting it would make
    # the number grow as you got through the queue.
    monkeypatch.setattr(
        "localai.status.pipeline_status",
        lambda *a, **k: {"installed": False, "last_exit": None, "dead_letter": []},
    )
    got = snapshot(_StubInbox([
        {"lane": "library", "read": True,
         "proposals": {"class-note": {"proposed": True}}},
        {"lane": "library", "read": True,
         "proposals": {"class-note": {"proposed": True}},
         "stages": {"class-note": {"status": "ok"}}},
        {"lane": "library", "read": True,
         "proposals": {"class-note": {"proposed": False}}},
    ]))
    assert got["inbox"]["offers"] == {"class-note": 1}
