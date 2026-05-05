"""Global hotkey listener using pynput for push-to-talk."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from pynput import keyboard

from localai.config import HotkeyConfig


def _parse_hotkey(spec: str) -> set[Any]:
    """Parse a hotkey spec like '<cmd>+<shift>+d' into a set of pynput keys."""
    keys: set[Any] = set()
    for part in spec.lower().split("+"):
        part = part.strip()
        if part in ("<cmd>", "cmd"):
            keys.add(keyboard.Key.cmd)
        elif part in ("<ctrl>", "ctrl"):
            keys.add(keyboard.Key.ctrl)
        elif part in ("<alt>", "alt", "<option>", "option"):
            keys.add(keyboard.Key.alt)
        elif part in ("<shift>", "shift"):
            keys.add(keyboard.Key.shift)
        elif len(part) == 1:
            keys.add(keyboard.KeyCode.from_char(part))
        else:
            keys.add(keyboard.KeyCode.from_char(part[-1]))
    return keys


class HotkeyManager:
    """Manages global hotkeys for dictation and assistant push-to-talk.

    Callbacks:
        on_dictation_start: called when dictation hotkey is pressed
        on_dictation_stop: called when dictation hotkey is released
        on_assistant_start: called when assistant hotkey is pressed
        on_assistant_stop: called when assistant hotkey is released
    """

    def __init__(self, config: HotkeyConfig) -> None:
        self._dictation_keys = _parse_hotkey(config.dictation)
        self._assistant_keys = _parse_hotkey(config.assistant)
        self._dispatch_keys = _parse_hotkey(config.dispatch)
        self._pressed: set[Any] = set()
        self._listener: keyboard.Listener | None = None
        self._dictation_active = False
        self._assistant_active = False
        self._dispatch_active = False
        self._lock = threading.Lock()

        self.on_dictation_start: Callable[[], None] | None = None
        self.on_dictation_stop: Callable[[], None] | None = None
        self.on_assistant_start: Callable[[], None] | None = None
        self.on_assistant_stop: Callable[[], None] | None = None
        self.on_dispatch_start: Callable[[], None] | None = None
        self.on_dispatch_stop: Callable[[], None] | None = None

    def start(self) -> None:
        """Start the keyboard listener in a daemon thread."""
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        """Stop the keyboard listener."""
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def _normalize_key(self, key: Any) -> Any:
        """Normalize key to match our parsed hotkey set."""
        # pynput gives Key.shift_l/shift_r, normalize to Key.shift etc.
        if hasattr(key, "name"):
            name = key.name
            if name.startswith("shift"):
                return keyboard.Key.shift
            if name.startswith("ctrl"):
                return keyboard.Key.ctrl
            if name.startswith("alt"):
                return keyboard.Key.alt
            if name in ("cmd", "cmd_l", "cmd_r"):
                return keyboard.Key.cmd
        if isinstance(key, keyboard.KeyCode) and key.char:
            return keyboard.KeyCode.from_char(key.char.lower())
        return key

    def _on_press(self, key: Any) -> None:
        normalized = self._normalize_key(key)
        with self._lock:
            self._pressed.add(normalized)

            if not self._dictation_active and self._dictation_keys <= self._pressed:
                self._dictation_active = True
                if self.on_dictation_start:
                    threading.Thread(target=self.on_dictation_start, daemon=True).start()

            if not self._assistant_active and self._assistant_keys <= self._pressed:
                self._assistant_active = True
                if self.on_assistant_start:
                    threading.Thread(target=self.on_assistant_start, daemon=True).start()

            if not self._dispatch_active and self._dispatch_keys <= self._pressed:
                self._dispatch_active = True
                if self.on_dispatch_start:
                    threading.Thread(target=self.on_dispatch_start, daemon=True).start()

    def _on_release(self, key: Any) -> None:
        normalized = self._normalize_key(key)
        with self._lock:
            self._pressed.discard(normalized)

            if self._dictation_active and not (self._dictation_keys <= self._pressed):
                self._dictation_active = False
                if self.on_dictation_stop:
                    threading.Thread(target=self.on_dictation_stop, daemon=True).start()

            if self._assistant_active and not (self._assistant_keys <= self._pressed):
                self._assistant_active = False
                if self.on_assistant_stop:
                    threading.Thread(target=self.on_assistant_stop, daemon=True).start()

            if self._dispatch_active and not (self._dispatch_keys <= self._pressed):
                self._dispatch_active = False
                if self.on_dispatch_stop:
                    threading.Thread(target=self.on_dispatch_stop, daemon=True).start()
