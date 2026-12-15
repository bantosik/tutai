"""clients/karabiner/install.py: what it writes into karabiner.json."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "clients/karabiner/install.py"
OTHER = {"description": "Someone else's rule", "manipulators": []}


def _run(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, check=False,
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    config = tmp_path / ".config/karabiner/karabiner.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"profiles": [
        {"name": "idle"},
        {"name": "used", "selected": True, "complex_modifications": {"rules": [OTHER]}},
    ]}))
    return tmp_path


def _rules(home: Path) -> list[dict]:
    data = json.loads((home / ".config/karabiner/karabiner.json").read_text())
    assert "complex_modifications" not in data["profiles"][0]
    return data["profiles"][1]["complex_modifications"]["rules"]


def test_keeps_other_rules_and_does_not_double_ours(home: Path) -> None:
    assert _run(home).returncode == 0
    first = _rules(home)
    assert first[0] == OTHER and len(first) == 5
    assert _run(home).returncode == 0
    assert _rules(home) == first


def test_commands_point_at_this_repo(home: Path) -> None:
    _run(home)
    scripts = [
        event["shell_command"].split()[0]
        for rule in _rules(home) for m in rule["manipulators"] for event in m.get("to", [])
        if "/clients/karabiner/" in event.get("shell_command", "")
    ]
    assert len(scripts) == 4
    assert all(os.access(s, os.X_OK) for s in scripts)


def test_flags_and_dry_run(home: Path) -> None:
    _run(home, "--dry-run")
    assert _rules(home) == [OTHER]
    assert not (home / "prompts").exists()
    _run(home, "--no-mouse", "--no-right-cmd", "--editor", "com.example.ed")
    text = json.dumps(_rules(home))
    assert "pointing_button" not in text and "right_command" not in text
    assert "open -b com.example.ed" in text


def test_without_karabiner_says_what_to_do(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.returncode != 0 and "open it once" in result.stderr
