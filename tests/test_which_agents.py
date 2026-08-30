"""The restart matrix must map files to agents correctly.

`scripts/which_agents.py` is the single source of truth for CLAUDE.md's
restart table — the Claude Code PostToolUse hook and `scripts/deploy.sh` both
read it. A wrong answer here means either a change that silently doesn't take
effect, or a spurious restart of a live agent.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load():
    """`scripts/` is not a package, so load the module by path."""
    path = REPO / "scripts" / "which_agents.py"
    spec = importlib.util.spec_from_file_location("which_agents", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules["which_agents"] = mod
    spec.loader.exec_module(mod)
    return mod


wa = _load()


@pytest.mark.parametrize(
    "path,expected",
    [
        ("src/localai/app.py", {"menubar"}),
        ("src/localai/wake_listener.py", {"menubar"}),
        ("src/localai/server.py", {"server"}),
        ("src/localai/inbox_ui.py", {"server"}),
        ("src/localai/registers.py", {"menubar", "server"}),
        ("src/localai/intent_prompts.py", {"menubar", "server"}),
        ("clients/streamdeck/src/plugin.ts", {"streamdeck"}),
        # CLI-only tools: neither long-running agent loads them.
        ("src/localai/doctor.py", set()),
        ("src/localai/cli_ocr.py", set()),
        # Skills are re-read from disk per invocation.
        ("src/localai/skills_builtin/ask.md", set()),
        # Not agent code at all.
        ("tests/test_registers.py", set()),
        ("docs/pipeline.md", set()),
        ("README.md", set()),
    ],
)
def test_mapping(path: str, expected: set[str]) -> None:
    assert wa.agents_for([path]) == expected


def test_unknown_package_module_defaults_to_both() -> None:
    """An unlisted module under src/localai/ must restart BOTH.

    The server imports broadly, so "no restart needed" is the dangerous
    direction to guess wrong in: the change silently doesn't apply.
    """
    assert wa.agents_for(["src/localai/some_brand_new_module.py"]) == {
        "menubar",
        "server",
    }


def test_absolute_paths_resolve_the_same_as_relative() -> None:
    """The Claude Code hook passes ABSOLUTE paths.

    Regression guard for a real bug: the mapping originally tested
    `"localai" in Path(p).parts`, and since the project directory is itself
    named `localai`, every absolute path in the repo matched — a test file
    was reported as needing both agents restarted.
    """
    for rel in ("src/localai/server.py", "tests/test_registers.py", "README.md"):
        assert wa.agents_for([str(REPO / rel)]) == wa.agents_for([rel]), rel


def test_a_test_file_never_triggers_a_restart() -> None:
    """Stated separately because it is the exact false positive observed."""
    assert wa.agents_for([str(REPO / "tests" / "test_import_smoke.py")]) == set()


def test_config_yaml_restarts_both() -> None:
    assert wa.agents_for(["~/.config/localai/config.yaml"]) == {"menubar", "server"}


def test_multiple_paths_union() -> None:
    assert wa.agents_for(["src/localai/app.py", "src/localai/server.py"]) == {
        "menubar",
        "server",
    }


def test_every_owned_module_still_exists() -> None:
    """OWNERS must not drift from reality — a renamed module would otherwise
    silently fall through to the both-agents default forever."""
    pkg = REPO / "src" / "localai"
    missing = [name for name in wa.OWNERS if not (pkg / name).exists()]
    assert not missing, f"OWNERS names modules that no longer exist: {missing}"


def test_no_restart_modules_still_exist() -> None:
    pkg = REPO / "src" / "localai"
    missing = [name for name in wa.NO_RESTART if not (pkg / name).exists()]
    assert not missing, f"NO_RESTART names modules that no longer exist: {missing}"
