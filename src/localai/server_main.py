"""Entry point: localai-server — start the FastAPI server with uvicorn."""

from __future__ import annotations

import argparse
import os
import sys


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
