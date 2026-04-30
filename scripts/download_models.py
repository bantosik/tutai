#!/usr/bin/env python3
"""Download default models for LocalAI."""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description="Download LocalAI models")
    parser.add_argument(
        "--components",
        nargs="+",
        choices=["llm", "tts", "all"],
        default=["all"],
        help="Which components to download models for (default: all)",
    )
    args = parser.parse_args()

    # Add src to path for imports
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent / "src"))

    from localai.config import load_config
    from localai.models import download_default_models

    config = load_config()
    components = None if "all" in args.components else args.components
    download_default_models(config, components)


if __name__ == "__main__":
    main()
