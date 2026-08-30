"""Every module in the package must import cleanly.

Cheap insurance with a wide blast radius. Most of `src/localai/` has no unit
tests, but the single most common way this project breaks is an import that
stops resolving — a rename, a moved helper, a dependency dropped from
pyproject. When that happens to a module the menu-bar agent loads at startup,
the agent dies immediately and launchd respawns it forever; the failure looks
like "the app stopped working", not like a traceback anyone reads.

`test_audio_cue.py` already applies this idea by hand to two symbols
(mirroring app.py's import line). This generalises it to the whole package.
"""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import localai

# Standalone scripts shipped inside skills. They do their own sys.path
# manipulation and are executed as subprocesses, never imported as modules.
EXCLUDED_PREFIXES = ("localai.skills_builtin",)


def _module_names() -> list[str]:
    names = []
    for info in pkgutil.walk_packages(localai.__path__, prefix="localai."):
        if info.name.startswith(EXCLUDED_PREFIXES):
            continue
        names.append(info.name)
    return sorted(names)


MODULES = _module_names()


def test_discovery_found_the_package() -> None:
    """Guard the guard: if walk_packages silently returns nothing, every
    parametrised case below would vacuously pass."""
    assert len(MODULES) > 20, f"only found {len(MODULES)} modules: {MODULES}"


@pytest.mark.macos
@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str) -> None:
    """Marked `macos`: several modules import rumps/pyobjc or sounddevice at
    module scope, which only resolve on a Mac with the GUI extras installed."""
    importlib.import_module(name)
