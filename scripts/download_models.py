#!/usr/bin/env python3
"""Provision the models this repo owns, and report on the ones it does not.

Invoked by `make models`. See src/localai/models.py for why models are split
into three provisioning classes, and README > Models for the full table.
"""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    # scripts/ is not a package; make the src layout importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

    from localai.config import load_config
    from localai.models import provision_models

    return provision_models(load_config())


if __name__ == "__main__":
    sys.exit(main())
