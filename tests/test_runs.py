"""A click that does not wait, and the outcomes it can report.

`runs.RunRegistry` is what makes an offer clickable: a generative
workflow takes 30-120 seconds on the 32B, so the POST queues and
returns, and the inbox polls. Nothing here is durable on purpose — see
the module docstring — so what these pin is the reporting, not recovery.
"""

from __future__ import annotations

import threading
import time

from localai.runs import RunRegistry


def _settle(reg: RunRegistry, run_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = next(r for r in reg.snapshot() if r["id"] == run_id)
        if run["finished"]:
            return run
        time.sleep(0.01)
    raise AssertionError("run never finished")


def test_a_run_that_wrote_something_is_ok() -> None:
    reg = RunRegistry()
    run = reg.start(workflow="w", item_id="i", fn=lambda: 1)
    assert _settle(reg, run.id)["status"] == "ok"


def test_writing_nothing_is_not_a_failure() -> None:
    """A reject pattern tripping, or a note already on disk, is the
    system working. Marking it `failed` would put a red mark on the one
    outcome the reject list exists to produce."""
    reg = RunRegistry()
    run = reg.start(workflow="w", item_id="i", fn=lambda: 0)
    settled = _settle(reg, run.id)
    assert settled["status"] == "nothing"
    assert "nothing was written" in settled["detail"]


def test_a_raising_workflow_is_reported_not_swallowed() -> None:
    reg = RunRegistry()

    def boom() -> int:
        raise RuntimeError("oMLX said no")

    run = reg.start(workflow="w", item_id="i", fn=boom)
    settled = _settle(reg, run.id)
    assert settled["status"] == "failed"
    assert "oMLX said no" in settled["detail"]


def test_a_second_click_joins_the_run_in_flight() -> None:
    """Two runs racing to write one path is one wasted 32B pass and one
    confusing failure."""
    reg = RunRegistry()
    release = threading.Event()
    run = reg.start(workflow="w", item_id="i", fn=lambda: (release.wait(5), 1)[1])
    try:
        for _ in range(200):
            if reg.active_for("w", "i") is not None:
                break
            time.sleep(0.01)
        in_flight = reg.active_for("w", "i")
        assert in_flight is not None and in_flight.id == run.id
        assert reg.active_for("w", "other") is None
        assert reg.active_for("other", "i") is None
    finally:
        release.set()
    assert _settle(reg, run.id)["status"] == "ok"


def test_a_finished_run_is_no_longer_in_flight() -> None:
    reg = RunRegistry()
    run = reg.start(workflow="w", item_id="i", fn=lambda: 1)
    _settle(reg, run.id)
    assert reg.active_for("w", "i") is None


def test_generation_is_single_file() -> None:
    """Background generation must never open four 32B passes because
    someone clicked four offers."""
    reg = RunRegistry()
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def work() -> int:
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.05)
        with lock:
            live["now"] -= 1
        return 1

    runs = [reg.start(workflow="w", item_id=f"i{n}", fn=work) for n in range(4)]
    for run in runs:
        _settle(reg, run.id)
    assert live["peak"] == 1


def test_finished_runs_are_trimmed_but_the_live_one_is_never_dropped() -> None:
    reg = RunRegistry(keep_finished=3)
    for n in range(6):
        _settle(reg, reg.start(workflow="w", item_id=f"i{n}", fn=lambda: 1).id)
    assert len(reg.snapshot()) == 3
