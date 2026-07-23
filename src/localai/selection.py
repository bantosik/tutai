"""Selection + clipboard context snapshot.

Solves the race analysed for long-running skills: the voice pipeline
used to read the clipboard only at dispatch time — 2-8s after the user
stopped speaking (STT + classify) — so copying the *next* snippet in
that window attached it to the *old* command. The fix: snapshot the
clipboard (and, when wanted, the current text selection) the moment the
wake word fires, and thread that snapshot through to dispatch. Rule:
"what you had when you summoned the assistant is what you meant."

Selection reading, two tiers:

1. **AX (Accessibility API)** — `AXSelectedText` of the focused UI
   element. Instant, doesn't touch the clipboard. Requires the process
   to be Accessibility-trusted; coverage is good in native apps, spotty
   in Chromium/Electron.
2. **Synthesized Cmd+C** — save clipboard, send ⌘C via System Events,
   poll NSPasteboard.changeCount, restore. Universal but intrusive, so
   it only runs when AX is *trusted yet returned empty* (the Chromium
   case) — if AX isn't trusted the keystroke would be blocked by the
   same permission gate anyway, so we don't even try.

Untrusted process ⇒ selection is always "" and callers fall back to the
clipboard — exactly the pre-selection behaviour, no new failure mode.

Used by WakeListener (snapshot-at-wake), pipeline._handle_llm_skill
(live fallback for ad-hoc calls) and server /skills/run (snapshot at
button press).
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

# How long the synth-copy tier waits for the pasteboard to change after
# sending ⌘C. Slow apps (big web pages) can take a beat to service copy.
_SYNTH_COPY_WAIT_S = 0.4
_SYNTH_COPY_POLL_S = 0.05


def read_clipboard() -> str:
    try:
        cp = subprocess.run(
            ["pbpaste"], capture_output=True, text=True, timeout=2.0, check=False,
        )
        return cp.stdout or ""
    except Exception:
        logger.exception("pbpaste failed")
        return ""


def _write_clipboard(text: str) -> None:
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=2.0, check=False)
    except Exception:
        logger.exception("pbcopy failed")


def ax_trusted() -> bool:
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:
        return False


def prompt_ax_trust() -> bool:
    """Show the system Accessibility-permission dialog and register this
    process in the Privacy & Security → Accessibility list. This is THE
    way to grant a venv python: the System Settings file picker can't
    navigate into a hidden `.venv` and a grant on the symlink wouldn't
    match the resolved binary TCC actually checks. Returns current trust
    (False right after the prompt — the user still has to flip the
    toggle, then restart the process)."""
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
    except Exception:
        logger.exception("AX trust prompt failed")
        return False


def read_selection_ax() -> str:
    """Selected text of the focused UI element via Accessibility, or ""
    on any failure (not trusted, no focused element, app doesn't expose
    AXSelectedText — Chromium often doesn't)."""
    try:
        from ApplicationServices import (
            AXUIElementCopyAttributeValue,
            AXUIElementCreateSystemWide,
            kAXFocusedUIElementAttribute,
        )
        err, focused = AXUIElementCopyAttributeValue(
            AXUIElementCreateSystemWide(), kAXFocusedUIElementAttribute, None,
        )
        if err != 0 or focused is None:
            return ""
        err, value = AXUIElementCopyAttributeValue(focused, "AXSelectedText", None)
        if err != 0 or value is None:
            return ""
        return str(value)
    except Exception:
        logger.exception("AX selection read failed")
        return ""


def read_selection_synth_copy() -> str:
    """Selection via synthesized ⌘C: save clipboard → keystroke → poll
    changeCount → restore. Returns "" when nothing was copied (no
    selection, keystroke blocked). Restores the previous clipboard text
    on success — note: text only, rich flavors of the old clipboard are
    dropped, which is why this tier is a guarded fallback."""
    try:
        from AppKit import NSPasteboard
        pb = NSPasteboard.generalPasteboard()
        before_count = pb.changeCount()
        before_text = read_clipboard()
        cp = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to keystroke "c" using command down'],
            capture_output=True, text=True, timeout=3.0, check=False,
        )
        if cp.returncode != 0:
            logger.info("synth-copy keystroke refused: %s", (cp.stderr or "").strip())
            return ""
        deadline = time.monotonic() + _SYNTH_COPY_WAIT_S
        while time.monotonic() < deadline:
            if pb.changeCount() != before_count:
                break
            time.sleep(_SYNTH_COPY_POLL_S)
        if pb.changeCount() == before_count:
            return ""  # no selection to copy — clipboard untouched
        selection = read_clipboard()
        _write_clipboard(before_text)
        return selection
    except Exception:
        logger.exception("synth-copy selection read failed")
        return ""


def read_selection() -> str:
    """Best-effort current selection: AX first; synth ⌘C only when AX is
    trusted but came back empty (see module docstring)."""
    if not ax_trusted():
        return ""
    return read_selection_ax() or read_selection_synth_copy()


class ContextSnapshot:
    """Clipboard (+ optional selection) captured on a daemon thread.

    `start()` returns immediately — safe to call from the audio callback
    path. `wait()` blocks until capture finished (or timeout) and returns
    the snapshot dict; on timeout it returns whatever was captured so
    far, and dispatch-side live reads cover the gaps.
    """

    def __init__(
        self,
        include_selection: bool,
        *,
        clipboard_reader: Callable[[], str] = read_clipboard,
        selection_reader: Callable[[], str] = read_selection,
    ) -> None:
        self._include_selection = include_selection
        self._read_clipboard = clipboard_reader
        self._read_selection = selection_reader
        self._done = threading.Event()
        self._data: dict[str, str] = {}

    def start(self) -> "ContextSnapshot":
        threading.Thread(target=self._capture, daemon=True).start()
        return self

    def _capture(self) -> None:
        try:
            # Clipboard FIRST — synth-copy temporarily rewrites the
            # pasteboard, so the order guarantees our snapshot holds what
            # the user actually had.
            self._data["clipboard"] = self._read_clipboard()
            if self._include_selection:
                self._data["selection"] = self._read_selection()
        except Exception:
            logger.exception("context snapshot failed")
        finally:
            self._done.set()

    def wait(self, timeout: float = 2.0) -> dict[str, str]:
        if not self._done.wait(timeout):
            logger.warning("context snapshot still running after %.1fs", timeout)
        return dict(self._data)


def snapshot_factory(include_selection_fn: Callable[[], bool]) -> Callable[[], Any]:
    """Factory for WakeListener: each call starts a fresh snapshot.
    `include_selection_fn` is evaluated per wake (registry hot-reloads —
    a selection skill may appear/disappear between utterances)."""
    def _make() -> ContextSnapshot:
        try:
            include = bool(include_selection_fn())
        except Exception:
            include = False
        return ContextSnapshot(include).start()
    return _make
