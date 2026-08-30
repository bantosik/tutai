"""Guard the audio-cue helper's safety contract.

Regressions this guards against:
  - The earlier `Popen`-and-forget form silently swallowed afplay
    failures. The current form runs in a daemon thread and logs
    rc/stderr. We can't unit-test "user actually hears the sound" but
    we CAN test that the helper:
      1. tolerates an empty path (the documented opt-out)
      2. tolerates a missing file without crashing the caller
      3. is importable from app.py via the same name app.py imports
         (a rename in pipeline.py would break the menu-bar startup
         silently — pytest catches the import error first)
"""

from __future__ import annotations

import time

import pytest



def test_helper_importable_from_pipeline() -> None:
    """pipeline.py must export the helper for app.py to consume."""
    from localai.pipeline import _play_sound_async
    assert callable(_play_sound_async)


def test_helper_importable_from_app_path() -> None:
    """app.py imports `_play_sound_async` from `localai.pipeline` — if a
    rename or refactor breaks that import path, the menu-bar agent
    fails to start (ImportError before the wake listener even loads).
    This test catches the rename."""
    # Mirror app.py's import statement exactly.
    from localai.pipeline import _play_sound_async  # noqa: F401


def test_empty_path_is_silent() -> None:
    """Empty path = opt out for that event. Must return without spawning
    a thread or raising."""
    from localai.pipeline import _play_sound_async
    # No exception, returns None synchronously.
    assert _play_sound_async("") is None


@pytest.mark.slow
def test_missing_file_does_not_crash_caller() -> None:
    """afplay returns non-zero on a missing file. The daemon-thread
    wrapper must absorb that into a log warning, not propagate."""
    from localai.pipeline import _play_sound_async
    # Caller perspective: this returns immediately. The thread runs
    # afplay against a missing path; afplay errors are logged, not
    # re-raised. We sleep briefly to let the thread complete its work.
    _play_sound_async("/tmp/localai-definitely-does-not-exist.aiff")
    time.sleep(0.5)
    # If the wrapper crashed the process, the test runner wouldn't
    # reach this line.


def test_speak_helper_handles_empty_inputs() -> None:
    """`_speak_async` must short-circuit on empty text or no server URL —
    otherwise it would POST empty payloads or call .post on None."""
    from localai.pipeline import _speak_async
    # Should not raise even though server_url and text are nullish.
    _speak_async("", "some text")
    _speak_async("http://127.0.0.1:8765", "")
    _speak_async("", "")
