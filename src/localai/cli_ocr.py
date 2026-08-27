"""OCR CLI using Apple Vision — usable from Apple Shortcuts.

Usage:
    localai-ocr image.png
    localai-ocr screenshot.jpg --language en-US pl-PL --copy
    localai-ocr scan.pdf --format json
    localai-ocr image.png --languages   # list supported langs
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from localai.ocr import recognize_text, supported_languages
from localai.timing import measure


def main() -> int:
    with measure("cli.ocr.total"):
        return _main()


def _main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-ocr",
        description="Recognize text in an image using Apple Vision (free, on-device).",
    )
    parser.add_argument("image", nargs="?", type=Path, help="Image path (PNG, JPG, HEIC, PDF…)")
    parser.add_argument(
        "--language",
        "-l",
        action="append",
        default=None,
        help="Preferred language code, repeatable (e.g. -l en-US -l pl-PL). Default: auto.",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="text: lines joined by newlines (default). json: list of blocks with bbox + confidence.",
    )
    parser.add_argument("--fast", action="store_true", help="Faster, slightly lower accuracy.")
    parser.add_argument(
        "--no-correction",
        action="store_true",
        help="Skip language-correction post-processing.",
    )
    parser.add_argument("--copy", action="store_true", help="Also copy result to clipboard.")
    parser.add_argument("--output", type=Path, default=None, help="Write to file instead of stdout.")
    parser.add_argument(
        "--languages",
        action="store_true",
        help="List supported recognition languages and exit.",
    )
    args = parser.parse_args()

    if args.languages:
        print("\n".join(supported_languages(fast=args.fast)))
        return 0

    if args.image is None:
        parser.print_help(sys.stderr)
        return 1
    if not args.image.exists():
        print(f"Error: file not found: {args.image}", file=sys.stderr)
        return 1
    # Probe with a real open(): TCC denies protected locations (iCloud Drive,
    # Desktop/Documents/Downloads) at open(2) while stat(2) and access(2) still
    # succeed, so nothing cheaper detects it. Without this the failure surfaces
    # from inside client.ocr() and gets reported as "Server call failed".
    try:
        with open(args.image, "rb"):
            pass
    except OSError as exc:
        print(f"Error: cannot read {args.image}: {exc.strerror}", file=sys.stderr)
        return 1

    # Server fast-path
    from localai.client import get_server_url
    server = get_server_url()
    if server:
        print(f"Using server {server}...", file=sys.stderr)
        from localai import client
        try:
            with measure("cli.ocr.server_call"):
                result = client.ocr(server, args.image, languages=args.language, fast=args.fast)
        except Exception as exc:
            print(f"Server call failed: {exc}", file=sys.stderr)
            return 1
        plain_text = result["text"]
        if args.format == "json":
            output = json.dumps(result["blocks"], ensure_ascii=False, indent=2)
        else:
            output = plain_text
    else:
        try:
            with measure("cli.ocr.recognize") as m:
                blocks = recognize_text(
                    args.image,
                    languages=args.language,
                    fast=args.fast,
                    use_language_correction=not args.no_correction,
                )
                m["blocks"] = len(blocks)
        except Exception as exc:
            print(f"OCR failed: {exc}", file=sys.stderr)
            return 1

        plain_text = "\n".join(b.text for b in blocks)
        if args.format == "json":
            output = json.dumps(
                [
                    {
                        "text": b.text,
                        "confidence": round(b.confidence, 4),
                        "bbox": {"x": b.bbox[0], "y": b.bbox[1], "w": b.bbox[2], "h": b.bbox[3]},
                    }
                    for b in blocks
                ],
                ensure_ascii=False,
                indent=2,
            )
        else:
            output = plain_text

    if args.output:
        args.output.write_text(output, encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        print(output)

    if args.copy:
        proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
        proc.communicate(plain_text.encode("utf-8"))
        print("Copied to clipboard.", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
