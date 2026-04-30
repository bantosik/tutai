"""Lightweight timing instrumentation for visibility into pipeline phases.

Emits structured `[timing] <label> <seconds>` lines so you can see, at a glance,
where wall time is going. Output goes to stderr (so it doesn't pollute CLI
stdout pipes) and to the `localai.timing` logger (so the menu-bar app and
server pick it up too).

Disable entirely with `LOCALAI_TIMING=0`.

Two primitives:

    measure(label, **fields) — context manager for a single block.
        with measure("stt.transcribe") as m:
            text = model.transcribe(audio)
            m["chars"] = len(text)
        # → [timing] stt.transcribe 0.567s chars=128

    Phases(name) — accumulate per-step timings for a multi-step pipeline.
        ph = Phases("assistant")
        with ph.step("record"): ...
        with ph.step("stt"): ...
        ph.finish()
        # → [timing] assistant.record 1.234s
        # → [timing] assistant.stt 0.567s
        # → [timing] assistant.total 1.801s (record=1.234s, stt=0.567s)
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

logger = logging.getLogger("localai.timing")

_DISABLED_VALUES = {"0", "false", "no", "off"}


def _enabled() -> bool:
    return os.environ.get("LOCALAI_TIMING", "1").lower() not in _DISABLED_VALUES


def _emit(line: str) -> None:
    if not _enabled():
        return
    logger.info(line)
    print(line, file=sys.stderr, flush=True)


def _format_extras(extras: dict[str, object]) -> str:
    if not extras:
        return ""
    return " " + " ".join(f"{k}={v}" for k, v in extras.items())


@contextmanager
def measure(label: str, **fields: object) -> Iterator[dict]:
    """Time a code block. The yielded dict can be populated with metrics
    (e.g. token counts, char counts) that are appended to the timing line."""
    info: dict[str, object] = {}
    t0 = time.perf_counter()
    try:
        yield info
    finally:
        elapsed = time.perf_counter() - t0
        merged = {**fields, **info}
        _emit(f"[timing] {label} {elapsed:.3f}s{_format_extras(merged)}")


class Phases:
    """Collects timings for a sequence of named steps and emits a summary."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._t0 = time.perf_counter()
        self._steps: list[tuple[str, float]] = []

    @contextmanager
    def step(self, label: str, **fields: object) -> Iterator[dict]:
        info: dict[str, object] = {}
        s0 = time.perf_counter()
        try:
            yield info
        finally:
            elapsed = time.perf_counter() - s0
            self._steps.append((label, elapsed))
            merged = {**fields, **info}
            _emit(f"[timing] {self.name}.{label} {elapsed:.3f}s{_format_extras(merged)}")

    def finish(self, **fields: object) -> float:
        total = time.perf_counter() - self._t0
        breakdown = ", ".join(f"{lbl}={t:.3f}s" for lbl, t in self._steps)
        suffix = f" ({breakdown})" if breakdown else ""
        merged_extras = _format_extras(fields)
        _emit(f"[timing] {self.name}.total {total:.3f}s{suffix}{merged_extras}")
        return total
