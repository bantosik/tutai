"""LLM inference. Public `LLMInference` dispatches to a backend.

Backends:
- "local"  → llama-cpp-python loading a GGUF file with Metal acceleration.
              Default. Works offline, no extra processes.
- "remote" → HTTP delegation to an OpenAI-compatible server. Currently the
              project default points at llama.cpp's `llama-server` (Q4_K_M
              GGUF + `--cache-reuse 256`) for the long /intent system prompt.
              Other supported endpoints: oMLX (auto-discovered as fallback),
              vLLM, TGI, LM Studio. Unlocks prefix KV-cache reuse so the
              system prompt is processed once and cached across calls.

Pick via `models.llm_backend` in config (default `"local"` for backward
compatibility). Both backends implement the same `load() / generate() /
generate_stream() / is_loaded` interface and emit `[timing] llm.load` and
`[timing] llm.generate` lines tagged with `backend=<name>`.

Server endpoints `/llm` and `/intent` route through this wrapper so changing
the backend in config (or via env vars for remote) takes effect on next
server restart with no endpoint code changes.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from localai.config import ModelConfig
from localai.timing import _emit, measure


class _LocalBackend:
    """llama-cpp-python with Metal GPU offloading. The original backend."""

    name = "local"

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._model = None

    def load(self) -> None:
        if not self._config.llm_model:
            raise RuntimeError("No LLM model path configured. Set models.llm_model in config.")

        try:
            from llama_cpp import Llama
        except ImportError as exc:
            raise RuntimeError(
                "llm_backend 'local' needs llama-cpp-python, which is now an "
                "optional extra: CMAKE_ARGS=\"-DGGML_METAL=on\" "
                ".venv/bin/pip install -e '.[llama]'  (or use llm_backend: remote)"
            ) from exc

        model_path = str(Path(self._config.llm_model).expanduser())
        with measure("llm.load", model=Path(model_path).name, backend=self.name):
            self._model = Llama(
                model_path=model_path,
                n_gpu_layers=self._config.llm_n_gpu_layers,
                n_ctx=self._config.llm_context_length,
                verbose=False,
            )

    @staticmethod
    def _build_messages(prompt: str, system: str) -> list[dict]:
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return messages

    def generate(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> str:
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")
        with measure("llm.generate", backend=self.name) as m:
            response = self._model.create_chat_completion(
                messages=self._build_messages(prompt, system),
                max_tokens=max_tokens,
                temperature=temperature,
            )
            usage = response.get("usage") or {}
            m["in_tok"] = usage.get("prompt_tokens", "?")
            m["out_tok"] = usage.get("completion_tokens", "?")
        return response["choices"][0]["message"]["content"]

    def generate_stream(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        stream = self._model.create_chat_completion(
            messages=self._build_messages(prompt, system),
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        t0 = time.perf_counter()
        first_token_at: float | None = None
        out_tokens = 0
        try:
            for chunk in stream:
                delta = chunk["choices"][0].get("delta", {})
                content = delta.get("content", "")
                if content:
                    if first_token_at is None:
                        first_token_at = time.perf_counter() - t0
                    out_tokens += 1
                    yield content
        finally:
            elapsed = time.perf_counter() - t0
            ttft = f"{first_token_at:.3f}s" if first_token_at is not None else "n/a"
            tps = f"{out_tokens / elapsed:.1f}" if elapsed > 0 else "?"
            _emit(
                f"[timing] llm.stream {elapsed:.3f}s "
                f"out_tok={out_tokens} ttft={ttft} tok/s={tps} backend={self.name}"
            )

    @property
    def is_loaded(self) -> bool:
        return self._model is not None


class LLMInference:
    """Public LLM interface. Dispatches to the configured backend.

    Kept named `LLMInference` for backward compatibility with menu-bar
    pipeline, CLIs, and existing test code that holds the wrapper directly.
    """

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        backend_name = (getattr(config, "llm_backend", "local") or "local").lower()
        if backend_name == "remote":
            # Lazy import so local-only users don't load httpx unless needed.
            from localai.llm_remote import _RemoteBackend
            self._impl = _RemoteBackend(config)
        elif backend_name == "local":
            self._impl = _LocalBackend(config)
        else:
            raise ValueError(
                f"Unknown llm_backend {backend_name!r}; expected 'local' or 'remote'"
            )

    @property
    def backend(self) -> str:
        return self._impl.name

    def load(self) -> None:
        self._impl.load()

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> str:
        return self._impl.generate(prompt, system_prompt, max_tokens, temperature)

    def generate_stream(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        return self._impl.generate_stream(prompt, system_prompt, max_tokens, temperature)

    @property
    def is_loaded(self) -> bool:
        return self._impl.is_loaded
