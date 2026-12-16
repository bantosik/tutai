"""Insert text into the focused application via clipboard paste."""

from __future__ import annotations

import subprocess
import time

from Quartz import (
    CGEventCreateKeyboardEvent,  # pyright: ignore[reportAttributeAccessIssue]
    CGEventPost,  # pyright: ignore[reportAttributeAccessIssue]
    CGEventSetFlags,  # pyright: ignore[reportAttributeAccessIssue]
    kCGEventFlagMaskCommand,  # pyright: ignore[reportAttributeAccessIssue]
    kCGHIDEventTap,  # pyright: ignore[reportAttributeAccessIssue]
)

# macOS virtual key code for 'V'
_KEY_V = 9


def insert_text(text: str) -> None:
    """Insert text into the focused text field by pasting from clipboard.

    Saves and restores the previous clipboard contents.
    """
    # Save current clipboard
    old_clipboard = subprocess.run(["pbpaste"], capture_output=True).stdout

    # Copy new text to clipboard
    proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
    proc.communicate(text.encode("utf-8"))

    # Small delay to ensure clipboard is ready
    time.sleep(0.05)

    # Simulate Cmd+V
    _simulate_paste()

    # Restore old clipboard after paste completes
    time.sleep(0.1)
    proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
    proc.communicate(old_clipboard)


def paste_clipboard() -> None:
    """⌘V whatever is on the clipboard now, into the focused app."""
    time.sleep(0.05)
    _simulate_paste()


def _simulate_paste() -> None:
    """Simulate Cmd+V keystroke using Quartz CGEvent."""
    # Key down
    event_down = CGEventCreateKeyboardEvent(None, _KEY_V, True)
    CGEventSetFlags(event_down, kCGEventFlagMaskCommand)

    # Key up
    event_up = CGEventCreateKeyboardEvent(None, _KEY_V, False)
    CGEventSetFlags(event_up, kCGEventFlagMaskCommand)

    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)
