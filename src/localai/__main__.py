"""Entry point for LocalAI: python -m localai."""

from __future__ import annotations

import fcntl
import sys
from pathlib import Path
from typing import IO


_LOCK_PATH = Path("~/.local/share/localai/app.lock").expanduser()


def _acquire_single_instance_lock() -> IO[str] | None:
    """Return the open file holding an exclusive flock, or None if another
    instance owns it. The lock is released when this process exits — flock
    is tied to the file descriptor, so stale pid files aren't an issue."""
    _LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = open(_LOCK_PATH, "w")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        return None
    return fd


def main() -> None:
    lock = _acquire_single_instance_lock()
    if lock is None:
        print(
            "LocalAI is already running. Quit the existing instance first "
            f"(lock at {_LOCK_PATH}).",
            file=sys.stderr,
        )
        sys.exit(1)

    from localai.app import LocalAIApp
    from localai.config import load_config

    # Accessibility is no longer required (push-to-talk hotkeys removed).
    # Microphone access prompts on first stream open; AppleScript automation
    # prompts per-app the first time the dispatcher touches Notes/Calendar/etc.
    config = load_config()
    app = LocalAIApp(config)
    app.run()


if __name__ == "__main__":
    main()
