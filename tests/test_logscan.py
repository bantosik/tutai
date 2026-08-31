"""The log scanner must suppress the known and surface the unknown.

Both directions matter equally. Too little filtering and the real failure is
buried (the original problem: 3 meaningful tracebacks inside 42,000 lines).
Too much and the allowlist becomes a way to hide failures — so there is an
explicit test that a novel error is never swallowed.
"""

from __future__ import annotations

import pytest

from localai.logscan import (
    BENIGN,
    LOOP_THRESHOLD,
    is_benign,
    log_level,
    normalise,
    read_lines,
    scan,
    strip_timestamp,
)

TRACEBACK = """Traceback (most recent call last):
  File "/x/rumps.py", line 1001, in callback_
    return _internal.call_as_function_or_method(callback, self)
  File "/x/wake_listener.py", line 286, in resume
    self._open_stream()
sounddevice.PortAudioError: Error opening InputStream: Internal PortAudio error [PaErrorCode -9986]""".splitlines()


# ── normalisation ────────────────────────────────────────────────────────

def test_varying_pids_collapse_to_one_shape() -> None:
    a = normalise("dyld[760]: Library not loaded: /opt/homebrew/x/Python")
    b = normalise("dyld[764]: Library not loaded: /opt/homebrew/x/Python")
    assert a == b


def test_different_errors_keep_different_shapes() -> None:
    assert normalise("ValueError: bad input") != normalise("KeyError: bad input")


# ── the allowlist ────────────────────────────────────────────────────────

def test_every_benign_pattern_documents_why() -> None:
    """An allowlist nobody can audit is a way to hide failures."""
    for pattern, why in BENIGN:
        assert why.strip(), f"BENIGN entry {pattern!r} has no reason"


def test_normal_operation_is_filtered() -> None:
    for line in (
        "[timing] http GET /inbox/items 0.002s status=200",
        "[wake] score=0.42 (threshold=0.50)",
        "[icon] state=listening symbol=waveform",
        "[skills.classify] in='Translate to Polish' → translate",
    ):
        assert is_benign(line), line


def test_a_novel_error_is_never_filtered() -> None:
    """The whole value proposition: things nobody wrote a pattern for."""
    for line in (
        "RuntimeError: something nobody anticipated",
        "[wake] mic device disappeared mid-capture",
        "CRITICAL: model file corrupt",
    ):
        assert not is_benign(line), line


def test_allowlist_survives_the_timestamp_prefix() -> None:
    """Entry points now configure `logging` with an asctime format, so the
    same event appears both bare (raw prints) and timestamped. If the
    allowlist anchored naively on `^`, adding timestamps would silently
    disable all of it."""
    bare = "[wake] score=0.42 (threshold=0.50)"
    stamped = "2026-08-28 15:33:30,438 [INFO] localai.wake_listener: " + bare
    assert is_benign(bare) and is_benign(stamped)
    assert strip_timestamp(stamped) == bare
    assert normalise(bare) == normalise(stamped)


def test_timestamped_novel_error_still_surfaces() -> None:
    assert not is_benign("2026-08-28 15:33:30,438 [ERROR] localai.app: new failure")


def test_routine_log_levels_are_filtered_by_level_not_by_text() -> None:
    """Startup chatter goes through the logging module at INFO. Filtering on
    the level rather than the message means a *new* INFO message needs no new
    allowlist entry — while nothing at WARNING or above can ever be filtered
    this way, so a real failure cannot slip through."""
    assert is_benign("2026-08-28 15:39:55,935 [INFO] localai.server: server ready")
    assert is_benign("2026-08-28 15:39:55,935 [DEBUG] localai.x: chatty detail")


@pytest.mark.parametrize("level", ["WARNING", "ERROR", "CRITICAL"])
def test_problem_levels_are_never_auto_filtered(level: str) -> None:
    line = f"2026-08-28 15:39:55,935 [{level}] localai.app: trouble"
    assert not is_benign(line), f"{level} must never be filtered by level"


def test_log_level_extraction() -> None:
    assert log_level("2026-08-28 15:39:55,935 [INFO] localai.server: x") == "INFO"
    assert log_level("[wake] score=0.42") is None


# ── grouping ─────────────────────────────────────────────────────────────

def test_traceback_is_reported_once_keyed_by_its_exception() -> None:
    f = scan(TRACEBACK)
    assert len(f.tracebacks) == 1
    assert "PortAudioError" in f.tracebacks[0].sample
    # Frame lines must not also show up as unknown noise.
    assert not any("call_as_function_or_method" in u.sample for u in f.unknown)


def test_repeated_tracebacks_collapse_with_a_count() -> None:
    f = scan(TRACEBACK * 3)
    assert len(f.tracebacks) == 1
    assert f.tracebacks[0].count == 3


def test_repetition_beyond_the_threshold_is_a_loop() -> None:
    lines = ["dyld[%d]: Library not loaded: /opt/x/Python" % i for i in range(500)]
    f = scan(lines)
    assert len(f.loops) == 1
    assert f.loops[0].count == 500
    assert not f.unknown


def test_a_handful_of_occurrences_is_not_a_loop() -> None:
    lines = ["something odd happened"] * (LOOP_THRESHOLD - 1)
    f = scan(lines)
    assert not f.loops and len(f.unknown) == 1


def test_clean_log_yields_no_findings() -> None:
    f = scan(["[timing] http GET /health 0.001s status=200"] * 100)
    assert f.total == 0
    assert f.benign_counts


def test_findings_are_ordered_by_frequency() -> None:
    f = scan(["error alpha"] * 3 + ["error beta"] * 7)
    assert [x.count for x in f.unknown] == [7, 3]


# ── offsets ──────────────────────────────────────────────────────────────

def test_offset_reads_only_new_lines(tmp_path) -> None:
    p = tmp_path / "x.log"
    p.write_text("one\ntwo\n")
    lines, off = read_lines(p, 0)
    assert lines == ["one", "two"]

    with p.open("a") as fh:
        fh.write("three\n")
    lines2, off2 = read_lines(p, off)
    assert lines2 == ["three"]
    assert off2 > off


def test_truncated_file_is_re_read_from_the_start(tmp_path) -> None:
    """install.sh truncates the agent log. A stored offset past the new end
    would otherwise make the scanner skip the file silently forever."""
    p = tmp_path / "x.log"
    p.write_text("plenty of content here\n" * 50)
    _, off = read_lines(p, 0)
    p.write_text("fresh\n")
    lines, _ = read_lines(p, off)
    assert lines == ["fresh"]


def test_missing_file_is_not_an_error(tmp_path) -> None:
    assert read_lines(tmp_path / "nope.log", 0) == ([], 0)


# ── JSONL event lines (the voice-memo pipeline) ──────────────────────────

def test_jsonl_events_shape_by_stage_level_event() -> None:
    # Same failure, three different recordings: one finding with a count,
    # not three findings. The filenames match none of the generic
    # substitutions, so without the JSON branch these never collapse.
    def line(name: str) -> str:
        return (
            '{"ts": "2026-08-27T09:12:20+02:00", "stage": "vmtranscribe", '
            f'"level": "warn", "event": "failed", "file": "{name}", '
            '"error": "ffmpeg could not decode the audio", "attempts": 2}'
        )

    shapes = {normalise(line(n)) for n in
              ("20250320 223714-9769F1AA.m4a", "20250827 201452-1A807D00.m4a",
               "20251018 114624-24313919.m4a")}
    assert shapes == {"vmtranscribe warn failed"}


def test_jsonl_different_events_stay_distinct() -> None:
    base = '{"ts": "2026-08-31T13:13:49+02:00", "stage": "vmtranscribe", "level": "error", '
    assert (normalise(base + '"event": "gave_up"}')
            != normalise(base + '"event": "pass_abandoned"}'))


def test_pipeline_info_lines_are_benign_by_level_not_by_event_name() -> None:
    # A future stage's new info event must not need a new pattern here,
    # and a new failure must not be hidden by one.
    info = ('{"ts": "2026-08-31T13:28:54+02:00", "stage": "vmtranscribe", '
            '"level": "info", "event": "some_future_event", "file": "x.m4a"}')
    err = ('{"ts": "2026-08-31T13:13:49+02:00", "stage": "vmtranscribe", '
           '"level": "error", "event": "pass_abandoned", "error": "oMLX returned 500"}')
    assert is_benign(info)
    assert not is_benign(err)


def test_non_json_line_still_uses_the_generic_shape() -> None:
    assert normalise("dyld[760]: Library not loaded") == normalise("dyld[764]: Library not loaded")
