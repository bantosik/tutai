"""Pytest fixtures.

Importable fakes live in `tests/helpers.py` — this file holds only fixtures,
so nothing needs to import from conftest.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from localai.registers import RegisterFile


@pytest.fixture()
def regs(tmp_path: Path) -> RegisterFile:
    return RegisterFile(path=tmp_path / "registers.json")
