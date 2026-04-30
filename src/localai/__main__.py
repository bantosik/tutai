"""Entry point for LocalAI: python -m localai."""

from __future__ import annotations

import sys


def main() -> None:
    from localai.config import load_config
    from localai.permissions import check_accessibility, request_accessibility

    config = load_config()

    if not check_accessibility():
        print("LocalAI requires Accessibility permissions to function.")
        print("Opening System Settings...")
        request_accessibility()
        print("Please grant permissions and restart LocalAI.")
        sys.exit(1)

    from localai.app import LocalAIApp

    app = LocalAIApp(config)
    app.run()


if __name__ == "__main__":
    main()
