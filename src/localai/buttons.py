"""Push buttons for capture: a mouse button (or F-key) instead of the wake word.

Two actions, both handed to `WakeListener.request_capture`:

- **dictation** — starts a capture already marked as the dictation skill,
  so the long capture profile applies from the first sample and nothing
  has to hear "dyktuj" on a two-second prefix first.
- **command** — starts an ordinary capture; prefix detection and the
  classifier decide what it is, exactly as after the wake word.

Pressing either while a capture runs stops it. Holding one is push-to-talk:
silence does not end the capture while the button is down, and letting go
does. A release sooner than `HOLD_S` after the press is a tap, and leaves
the capture running.

The listener is a Quartz event tap on the main run loop. It is active
(can swallow the click) when the process holds the Accessibility grant,
and falls back to listen-only when it does not — the binding still works
but the click also reaches the app under the cursor, so a side button is
also Back in the browser. The fallback is logged rather than silent.

The callback does nothing but look the event up and hand off: a tap whose
callback is slow gets disabled by the system (kCGEventTapDisabledByTimeout),
which is re-enabled here when it happens.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

ACTION_DICTATION = "dictation"
ACTION_COMMAND = "command"

# A press held at least this long is push-to-talk rather than a tap. Long
# enough that a lazy click on a mouse button still counts as a tap.
HOLD_S = 0.6

# macOS virtual key codes. Only F13–F20: keys no keyboard layout types
# with, which is what mouse vendor software can safely be told to send.
_FKEYS = {
    "f13": 105, "f14": 107, "f15": 113, "f16": 106,
    "f17": 64, "f18": 79, "f19": 80, "f20": 90,
}

# CGEventType values (stable ABI; named here so the pure parts of this
# module import without Quartz).
_KEY_DOWN, _KEY_UP = 10, 11
_OTHER_MOUSE_DOWN, _OTHER_MOUSE_UP = 25, 26
_TAP_DISABLED_BY_TIMEOUT = 0xFFFFFFFE
_TAP_DISABLED_BY_USER_INPUT = 0xFFFFFFFF


@dataclass(frozen=True)
class Binding:
    device: str  # "mouse" | "key"
    code: int


def parse_binding(spec: str) -> Binding | None:
    """`mouse:4` / `key:f18` → Binding; empty → None (button disabled).

    Left and right click (0, 1) are refused: binding them would make the
    mouse unusable, and swallowing them would make it worse."""
    spec = (spec or "").strip().lower()
    if not spec:
        return None
    device, _, value = spec.partition(":")
    if device == "mouse":
        try:
            n = int(value)
        except ValueError:
            raise ValueError(f"bad mouse button in {spec!r}") from None
        if n < 2:
            raise ValueError(f"{spec!r}: buttons 0/1 are left/right click")
        return Binding("mouse", n)
    if device == "key":
        if value not in _FKEYS:
            raise ValueError(f"{spec!r}: supported keys are {', '.join(_FKEYS)}")
        return Binding("key", _FKEYS[value])
    raise ValueError(f"{spec!r}: expected mouse:<n> or key:<f13-f20>")


class ButtonMap:
    """Binding → action lookup, and the press/release decision for one event."""

    def __init__(self, bindings: dict[str, Binding | None]) -> None:
        self._by_binding: dict[Binding, str] = {}
        for action, binding in bindings.items():
            if binding is None:
                continue
            if binding in self._by_binding:
                raise ValueError(
                    f"{action} and {self._by_binding[binding]} share one button"
                )
            self._by_binding[binding] = action

    def __bool__(self) -> bool:
        return bool(self._by_binding)

    @property
    def wants_keys(self) -> bool:
        return any(b.device == "key" for b in self._by_binding)

    @property
    def wants_mouse(self) -> bool:
        return any(b.device == "mouse" for b in self._by_binding)

    def classify(
        self, event_type: int, code: int, autorepeat: bool = False
    ) -> tuple[str | None, bool]:
        """(action to fire or None, whether this event is a bound one).

        Fires on press only; the release of a bound button is still
        reported as bound so it can be swallowed along with its press —
        an app that sees a lone mouse-up gets confused."""
        if event_type in (_OTHER_MOUSE_DOWN, _OTHER_MOUSE_UP):
            action = self._by_binding.get(Binding("mouse", code))
        elif event_type in (_KEY_DOWN, _KEY_UP):
            action = self._by_binding.get(Binding("key", code))
        else:
            return None, False
        if action is None:
            return None, False
        pressed = event_type in (_OTHER_MOUSE_DOWN, _KEY_DOWN) and not autorepeat
        return (action if pressed else None), True

    def released(self, event_type: int, code: int) -> bool:
        """Whether this event is a bound button coming back up."""
        if event_type == _OTHER_MOUSE_UP:
            return Binding("mouse", code) in self._by_binding
        if event_type == _KEY_UP:
            return Binding("key", code) in self._by_binding
        return False


def _log(msg: str) -> None:
    print(f"[buttons] {msg}", file=sys.stderr, flush=True)


class ButtonListener:
    """Owns the event tap. Install on the main thread (its run loop)."""

    def __init__(
        self,
        button_map: ButtonMap,
        on_action: Callable[[str], None],
        swallow: bool = True,
        on_release: Callable[[], None] | None = None,
    ) -> None:
        self._map = button_map
        self._on_action = on_action
        self._swallow = swallow
        self._on_release = on_release
        # Kept on self: the tap and its run-loop source die with their
        # last Python reference, and the callback with them.
        self._tap = None
        self._source = None
        self.active = False

    def install(self) -> bool:
        from Quartz import (
            CFMachPortCreateRunLoopSource,  # pyright: ignore[reportAttributeAccessIssue]
            CFRunLoopAddSource,  # pyright: ignore[reportAttributeAccessIssue]
            CFRunLoopGetMain,  # pyright: ignore[reportAttributeAccessIssue]
            CGEventMaskBit,  # pyright: ignore[reportAttributeAccessIssue]
            CGEventTapCreate,  # pyright: ignore[reportAttributeAccessIssue]
            CGEventTapEnable,  # pyright: ignore[reportAttributeAccessIssue]
            kCFRunLoopCommonModes,  # pyright: ignore[reportAttributeAccessIssue]
            kCGEventTapOptionDefault,  # pyright: ignore[reportAttributeAccessIssue]
            kCGEventTapOptionListenOnly,  # pyright: ignore[reportAttributeAccessIssue]
            kCGHeadInsertEventTap,  # pyright: ignore[reportAttributeAccessIssue]
            kCGSessionEventTap,  # pyright: ignore[reportAttributeAccessIssue]
        )

        if not self._map:
            return False
        mask = 0
        if self._map.wants_mouse:
            mask |= CGEventMaskBit(_OTHER_MOUSE_DOWN) | CGEventMaskBit(_OTHER_MOUSE_UP)
        if self._map.wants_keys:
            mask |= CGEventMaskBit(_KEY_DOWN) | CGEventMaskBit(_KEY_UP)

        options = [kCGEventTapOptionDefault] if self._swallow else []
        options.append(kCGEventTapOptionListenOnly)
        for option in options:
            tap = CGEventTapCreate(
                kCGSessionEventTap, kCGHeadInsertEventTap, option, mask,
                self._callback, None,
            )
            if tap is not None:
                break
        else:
            _log(
                "event tap refused — grant LocalAI Accessibility (menu → "
                "Enable Selection Access…) and kickstart the menu bar"
            )
            return False
        self.active = option == kCGEventTapOptionDefault
        if self._swallow and not self.active:
            _log("listen-only tap (no Accessibility): bound clicks also reach apps")
        self._tap = tap
        self._source = CFMachPortCreateRunLoopSource(None, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), self._source, kCFRunLoopCommonModes)
        CGEventTapEnable(tap, True)
        _log(f"installed ({'swallowing' if self.active else 'listen-only'})")
        return True

    def _callback(self, _proxy, event_type, event, _refcon):
        from Quartz import (
            CGEventGetIntegerValueField,  # pyright: ignore[reportAttributeAccessIssue]
            CGEventTapEnable,  # pyright: ignore[reportAttributeAccessIssue]
            kCGKeyboardEventAutorepeat,  # pyright: ignore[reportAttributeAccessIssue]
            kCGKeyboardEventKeycode,  # pyright: ignore[reportAttributeAccessIssue]
            kCGMouseEventButtonNumber,  # pyright: ignore[reportAttributeAccessIssue]
        )

        if event_type in (_TAP_DISABLED_BY_TIMEOUT, _TAP_DISABLED_BY_USER_INPUT):
            if self._tap is not None:
                CGEventTapEnable(self._tap, True)
            return event
        try:
            if event_type in (_KEY_DOWN, _KEY_UP):
                code = CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
                repeat = bool(CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat))
            else:
                code = CGEventGetIntegerValueField(event, kCGMouseEventButtonNumber)
                repeat = False
            action, bound = self._map.classify(event_type, int(code), repeat)
            if action is not None:
                self._on_action(action)
            elif self._on_release is not None and self._map.released(event_type, int(code)):
                self._on_release()
        except Exception:
            logger.exception("button callback failed")
            return event
        if bound and self.active:
            return None
        return event
