"""Command-line interface for text-to-speech — pipeable.

Reads text from stdin (if piped) or from positional argument, synthesizes
speech with Piper TTS, and either plays it through the default output
device or writes a WAV file to disk.

Usage:
    localai-tts "Hello, world."
    echo "Hello" | localai-tts
    localai-transcribe audio.opus | localai-llm "..." | localai-tts
    localai-tts "Save to file." --output speech.wav
"""

from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

from localai.config import load_config
from localai.timing import measure
from localai.tts import TextToSpeech


def _read_text(args: argparse.Namespace) -> str:
    pieces: list[str] = []
    if not sys.stdin.isatty():
        piped = sys.stdin.read().strip()
        if piped:
            pieces.append(piped)
    if args.text:
        pieces.append(args.text)
    return "\n\n".join(pieces).strip()


def main() -> int:
    with measure("cli.tts.total"):
        return _main()


def _main() -> int:
    parser = argparse.ArgumentParser(
        prog="localai-tts",
        description="Speak text via Piper TTS. Pipeable.",
    )
    parser.add_argument(
        "text",
        nargs="?",
        default="",
        help="Text to speak. If omitted, reads from stdin.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Path to Piper ONNX model (overrides config).",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to Piper voice JSON config (overrides config).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write WAV to this file instead of playing through speakers.",
    )
    args = parser.parse_args()

    text = _read_text(args)
    if not text:
        print("Error: no text given (use argument or pipe to stdin).", file=sys.stderr)
        return 1

    config = load_config()
    if args.model:
        config.models.tts_model = args.model
    if args.config:
        config.models.tts_config = args.config

    # Server fast-path
    from localai.client import get_server_url
    server = get_server_url()
    if server and not args.model:
        print(f"Using server {server}...", file=sys.stderr)
        from localai import client
        try:
            with measure("cli.tts.server_call", chars=len(text)):
                wav_bytes = client.tts_to_bytes(server, text)
        except Exception as exc:
            print(f"Server call failed: {exc}", file=sys.stderr)
            return 1
        if args.output:
            args.output.write_bytes(wav_bytes)
            print(f"Wrote {args.output}", file=sys.stderr)
        else:
            # Play through speakers
            import io
            import wave
            import numpy as np
            import sounddevice as sd
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
                sd.play(audio, samplerate=wf.getframerate())
                sd.wait()
        return 0

    if not config.models.tts_model:
        print(
            "Error: no TTS model configured. Set models.tts_model in "
            "~/.config/localai/config.yaml or pass --model.",
            file=sys.stderr,
        )
        return 1

    print(f"Loading TTS voice from {config.models.tts_model}...", file=sys.stderr)
    tts = TextToSpeech(config.models)
    try:
        tts.load()
    except Exception as exc:
        print(f"Failed to load TTS: {exc}", file=sys.stderr)
        return 1

    if args.output:
        # Synthesize to WAV file
        print(f"Synthesizing to {args.output}...", file=sys.stderr)
        try:
            with wave.open(str(args.output), "wb") as wav_file:
                tts._voice.synthesize_wav(text, wav_file)
            print(f"Wrote {args.output}", file=sys.stderr)
        except Exception as exc:
            print(f"Synthesis failed: {exc}", file=sys.stderr)
            return 1
    else:
        # Play through speakers
        print("Speaking...", file=sys.stderr)
        try:
            tts.speak(text)
        except Exception as exc:
            print(f"Playback failed: {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
