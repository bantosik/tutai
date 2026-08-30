"""Entry point: localai-server — start the FastAPI server with uvicorn."""

from __future__ import annotations

import argparse
import sys


def _configure_logging() -> None:
    """Attach a timestamped stderr handler to the root logger.

    Without this, `logger.exception(...)` reaches Python's lastResort handler
    and lands in the agent log as a bare traceback with no timestamp — which
    makes it impossible to tell a failure that just happened from one months
    old, in a log launchd never rotates. Diagnosing the resume-listening bug
    cost real time for exactly this reason.
    """
    import logging

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-server",
        description="Run the LocalAI model server (warm models behind HTTP).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code change (dev)")
    parser.add_argument("--log-level", default="info", help="uvicorn log level")
    args = parser.parse_args()
    _configure_logging()

    if args.host not in ("127.0.0.1", "localhost"):
        print(
            f"WARNING: Binding to {args.host}. The server has NO authentication. "
            "Use Tailscale, a private network, or a reverse proxy with auth.",
            file=sys.stderr,
        )

    import uvicorn

    uvicorn.run(
        "localai.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
