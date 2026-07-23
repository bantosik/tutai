"""ContextSnapshot capture ordering/fallbacks + selection permission mapping."""

import threading
import time

from localai.selection import ContextSnapshot
from localai.skills import required_permissions


def test_snapshot_captures_clipboard_only_when_selection_excluded():
    snap = ContextSnapshot(
        include_selection=False,
        clipboard_reader=lambda: "clip",
        selection_reader=lambda: (_ for _ in ()).throw(AssertionError("must not run")),
    ).start()
    data = snap.wait(timeout=1.0)
    assert data == {"clipboard": "clip"}


def test_snapshot_captures_clipboard_before_selection():
    order: list[str] = []

    def clip():
        order.append("clipboard")
        return "clip"

    def sel():
        order.append("selection")
        return "sel"

    data = ContextSnapshot(
        include_selection=True, clipboard_reader=clip, selection_reader=sel,
    ).start().wait(timeout=1.0)
    assert data == {"clipboard": "clip", "selection": "sel"}
    # Clipboard must be read first — the synth-⌘C selection tier rewrites
    # the pasteboard, so the reverse order would corrupt the snapshot.
    assert order == ["clipboard", "selection"]


def test_snapshot_wait_timeout_returns_partial():
    release = threading.Event()

    def slow_sel():
        release.wait(2.0)
        return "late"

    snap = ContextSnapshot(
        include_selection=True,
        clipboard_reader=lambda: "clip",
        selection_reader=slow_sel,
    ).start()
    t0 = time.monotonic()
    data = snap.wait(timeout=0.1)
    assert time.monotonic() - t0 < 1.0
    assert data.get("clipboard") == "clip"
    assert "selection" not in data  # not captured yet — caller falls back
    release.set()


def test_snapshot_reader_exception_still_completes():
    def boom():
        raise RuntimeError("pbpaste exploded")

    data = ContextSnapshot(
        include_selection=True, clipboard_reader=boom, selection_reader=lambda: "s",
    ).start().wait(timeout=1.0)
    # Clipboard failed before selection ran; wait() must not hang.
    assert data == {}


def test_selection_input_requires_selection_and_clipboard_read():
    perms = required_permissions(
        {"kind": "llm", "inputs": ["transcript", "selection"], "output": "inbox"}
    )
    assert {"selection.read", "clipboard.read", "inbox.write", "notify",
            "llm.complete"} <= perms
