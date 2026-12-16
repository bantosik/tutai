"""Command-line interface for LLM completion — pipeable.

Reads a prompt from stdin (if piped) or from positional argument, runs it
through the configured local LLM, and prints the response to stdout.

Usage:
    tutai-llm "What is the capital of France?"
    echo "Hello" | tutai-llm
    tutai-transcribe audio.opus | tutai-llm --system "Summarize this"
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from tutai.config import load_config
from tutai.llm import LLMInference
from tutai.timing import measure


def _read_prompt(args: argparse.Namespace) -> str:
    """Read the prompt from stdin (if piped) or from the positional argument.

    If both are present, they're concatenated: stdin first, then the argument
    is appended (useful for: `cat file.txt | tutai-llm "summarize the above"`).
    """
    pieces: list[str] = []

    # If stdin is not a TTY, read piped input
    if not sys.stdin.isatty():
        piped = sys.stdin.read().strip()
        if piped:
            pieces.append(piped)

    if args.prompt:
        pieces.append(args.prompt)

    return "\n\n".join(pieces).strip()


def main() -> int:
    with measure("cli.llm.total"):
        return _main()


def _main() -> int:
    parser = argparse.ArgumentParser(
        prog="tutai-llm",
        description="Run a prompt through the local LLM. Pipeable.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        default="",
        help="Prompt text. If omitted, reads from stdin.",
    )
    parser.add_argument(
        "--system",
        "-s",
        default=None,
        help="System prompt override (replaces the default in config).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model to use instead of the configured one: an oMLX model name, "
             "or a GGUF file path with llm_backend: local.",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Stream tokens to stdout as they're generated.",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy response to clipboard (in addition to stdout).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=512,
        help="Maximum tokens to generate (default: 512).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.7,
        help="Sampling temperature (default: 0.7).",
    )
    args = parser.parse_args()

    prompt = _read_prompt(args)
    if not prompt:
        print("Error: no prompt given (use argument or pipe to stdin).", file=sys.stderr)
        return 1

    # Load config and apply overrides
    config = load_config()
    if args.model:
        if config.models.llm_backend == "remote":
            config.models.llm_remote_model = args.model
        else:
            config.models.llm_model = args.model

    system_prompt = args.system if args.system is not None else config.system_prompt

    # Server fast-path
    from tutai.client import get_server_url
    server = get_server_url()
    if server and not args.model and not args.stream:
        print(f"Using server {server}...", file=sys.stderr)
        from tutai import client
        try:
            with measure("cli.llm.server_call"):
                response = client.llm(
                    server, prompt, system=system_prompt,
                    max_tokens=args.max_tokens, temperature=args.temperature,
                )
        except Exception as exc:
            print(f"Server call failed: {exc}", file=sys.stderr)
            return 1
        print(response)
        if args.copy:
            proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            proc.communicate(response.encode("utf-8"))
            print("Copied to clipboard.", file=sys.stderr)
        return 0

    remote = config.models.llm_backend == "remote"
    if not remote and not config.models.llm_model:
        print(
            "Error: no LLM model configured. Set models.llm_model in "
            "~/.config/tutai/config.yaml or pass --model.",
            file=sys.stderr,
        )
        return 1

    name = config.models.llm_remote_model if remote else config.models.llm_model
    print(f"Using LLM {name}...", file=sys.stderr)
    llm = LLMInference(config.models)
    try:
        llm.load()
    except Exception as exc:
        print(f"Failed to load LLM: {exc}", file=sys.stderr)
        return 1

    # Override generation params via the underlying model directly
    # (we patch the wrapper's calls below since LLMInference uses fixed params)
    print("Generating...", file=sys.stderr)
    try:
        if args.stream:
            chunks: list[str] = []
            for chunk in _stream(llm, prompt, system_prompt, args.max_tokens, args.temperature):
                chunks.append(chunk)
                print(chunk, end="", flush=True)
            print()  # final newline
            response = "".join(chunks).strip()
        else:
            response = _generate(llm, prompt, system_prompt, args.max_tokens, args.temperature)
            print(response)
    except Exception as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1

    if args.copy:
        proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
        proc.communicate(response.encode("utf-8"))
        print("Copied to clipboard.", file=sys.stderr)

    return 0


def _generate(llm: LLMInference, prompt: str, system_prompt: str, max_tokens: int, temperature: float) -> str:
    """Non-streaming generation through the wrapper so backend (local/remote) is honoured."""
    return llm.generate(prompt, system_prompt, max_tokens=max_tokens, temperature=temperature)


def _stream(llm: LLMInference, prompt: str, system_prompt: str, max_tokens: int, temperature: float):
    """Streaming generation through the wrapper — yields content chunks."""
    return llm.generate_stream(prompt, system_prompt, max_tokens=max_tokens, temperature=temperature)


if __name__ == "__main__":
    sys.exit(main())
