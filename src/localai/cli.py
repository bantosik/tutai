"""Command-line interface for transcription — usable from Apple Shortcuts.

Usage:
    localai-transcribe <audio-file> [--format text|json|srt]
                                    [--language LANG]
                                    [--model MODEL]
                                    [--copy]
                                    [--output FILE]

The transcribed text is printed to stdout (unless --output is given).
Errors go to stderr; exit code 0 on success, 1 on failure.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from localai.config import load_config
from localai.stt import SpeechToText
from localai.timing import measure


def _format_srt(segments: list[dict]) -> str:
    """Format segments as SRT subtitles."""
    def _ts(seconds: float) -> str:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        ms = int((seconds - int(seconds)) * 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{_ts(seg['start'])} --> {_ts(seg['end'])}")
        lines.append(seg["text"])
        lines.append("")
    return "\n".join(lines)


def _copy_to_clipboard(text: str) -> None:
    """Copy text to macOS clipboard via pbcopy."""
    proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
    proc.communicate(text.encode("utf-8"))


def main() -> int:
    with measure("cli.transcribe.total"):
        return _main()


def _main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-transcribe",
        description="Transcribe an audio file using faster-whisper.",
    )
    parser.add_argument("audio_file", type=Path, help="Path to audio/video file")
    parser.add_argument(
        "--format",
        choices=["text", "json", "srt"],
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "--language",
        default=None,
        help="Language code (e.g. 'en', 'pl', 'es'). Default: auto-detect.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Whisper model name (overrides config). E.g. 'tiny', 'base', 'small', 'large-v3'.",
    )
    parser.add_argument(
        "--backend",
        choices=["faster", "mlx"],
        default=None,
        help="Whisper backend (overrides config). 'faster' = faster-whisper (CPU int8); "
             "'mlx' = mlx-whisper (Apple Silicon Metal/ANE, much faster on M-series).",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy transcription to clipboard (in addition to stdout/file).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write to this file instead of stdout.",
    )
    args = parser.parse_args()

    if not args.audio_file.exists():
        print(f"Error: file not found: {args.audio_file}", file=sys.stderr)
        return 1

    # Server fast-path: if LOCALAI_SERVER is set, skip in-process model load.
    # `stt` stays None on that path — the --copy branch below must not assume
    # otherwise. (It happens to be safe today only because the server path
    # requires format == "text", which short-circuits the ternary; making the
    # None explicit means that coupling can't silently rot into a NameError,
    # which is exactly how the --copy crash in cli_ocr.py happened.)
    stt: SpeechToText | None = None
    from localai.client import get_server_url
    server = get_server_url()
    if server and args.format == "text":
        print(f"Using server {server}...", file=sys.stderr)
        from localai import client
        try:
            with measure("cli.transcribe.server_call"):
                output = client.transcribe(
                    server,
                    args.audio_file,
                    language=args.language,
                    model=args.model,
                    backend=args.backend,
                )
        except Exception as exc:
            print(f"Server call failed: {exc}", file=sys.stderr)
            return 1
    else:
        # Load config and apply CLI overrides
        config = load_config()
        if args.model:
            config.models.whisper_model = args.model
        if args.language:
            config.models.whisper_language = args.language
        if args.backend:
            config.models.whisper_backend = args.backend

        print(f"Loading model '{config.models.whisper_model}'...", file=sys.stderr)
        stt = SpeechToText(config.models)
        stt.load()

        print(f"Transcribing {args.audio_file}...", file=sys.stderr)
        try:
            if args.format == "text":
                output = stt.transcribe(args.audio_file)
            else:
                segments = stt.transcribe_with_segments(args.audio_file)
                if args.format == "json":
                    output = json.dumps(segments, ensure_ascii=False, indent=2)
                else:  # srt
                    output = _format_srt(segments)
        except Exception as exc:
            print(f"Transcription failed: {exc}", file=sys.stderr)
            return 1

    # Output
    if args.output:
        args.output.write_text(output, encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        print(output)

    if args.copy:
        # For non-text formats, copy the text-only version
        if args.format == "text" or stt is None:
            plain = output
        else:
            plain = stt.transcribe(args.audio_file)
        _copy_to_clipboard(plain)
        print("Copied to clipboard.", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
