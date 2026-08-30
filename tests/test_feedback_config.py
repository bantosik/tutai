"""Guard FeedbackConfig field names and YAML parsing.

Regressions this guards against:
  - Renaming a field (sound_done → sound_complete) without migrating the
    YAML — silently disabling the cue for every existing user.
  - The `feedback:` section in YAML not being wired through
    `_dict_to_config` (existing user configs would silently fall back
    to defaults instead of honoring overrides).
  - Default sound paths pointing at files that don't exist (would never
    be caught by syntax/type checking; only by an actual run).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from localai.config import AppConfig, FeedbackConfig, _dict_to_config


REQUIRED_FIELDS = ("sound_capture_start", "sound_capture_end", "sound_done", "sound_error")


def test_feedback_config_fields() -> None:
    """All four named cue events must remain on FeedbackConfig. Removing
    one is a silent feature drop — the call site is just a getattr."""
    fb = FeedbackConfig()
    for field in REQUIRED_FIELDS:
        assert hasattr(fb, field), f"FeedbackConfig lost field {field!r}"


@pytest.mark.macos
def test_default_sounds_exist() -> None:
    """Defaults point at /System/Library/Sounds/*.aiff — verify the files
    actually exist on this macOS install. A future macOS could drop one;
    catching at test time beats a silent no-op cue."""
    fb = FeedbackConfig()
    for field in REQUIRED_FIELDS:
        path = Path(getattr(fb, field))
        assert path.exists(), (
            f"FeedbackConfig.{field} = {path} — file does not exist. "
            f"Pick another sound from /System/Library/Sounds/ or set the "
            f"field to '' for silent."
        )


def test_yaml_override_one_field() -> None:
    """A YAML config can override a single sound field; the others must
    fall back to the dataclass defaults (deep-merge semantics)."""
    data = yaml.safe_load("""
    feedback:
      sound_done: /System/Library/Sounds/Glass.aiff
    """)
    cfg = _dict_to_config(data)
    assert cfg.feedback.sound_done == "/System/Library/Sounds/Glass.aiff"
    # Untouched fields keep defaults
    assert cfg.feedback.sound_capture_start == FeedbackConfig().sound_capture_start
    assert cfg.feedback.sound_capture_end == FeedbackConfig().sound_capture_end
    assert cfg.feedback.sound_error == FeedbackConfig().sound_error


def test_yaml_empty_string_disables_cue() -> None:
    """Empty path is the documented opt-out — verify it survives YAML
    round-trip (PyYAML deserializes empty strings unambiguously)."""
    data = yaml.safe_load("""
    feedback:
      sound_capture_start: ""
      sound_capture_end: ""
    """)
    cfg = _dict_to_config(data)
    assert cfg.feedback.sound_capture_start == ""
    assert cfg.feedback.sound_capture_end == ""


def test_no_feedback_section_uses_defaults() -> None:
    """Existing configs (no `feedback:` section) must work — old configs
    shouldn't be a migration burden."""
    cfg = _dict_to_config({"models": {}})
    assert cfg.feedback == FeedbackConfig()


def test_appconfig_has_feedback() -> None:
    """AppConfig must expose `feedback` so `self.config.feedback.X` keeps
    working at the call sites in pipeline.py and app.py."""
    app = AppConfig()
    assert isinstance(app.feedback, FeedbackConfig)
