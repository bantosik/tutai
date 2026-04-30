"""LLM inference using llama-cpp-python with Metal acceleration."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from localai.config import ModelConfig
from localai.timing import _emit, measure


class LLMInference:
    """Wrapper around llama-cpp-python for local LLM chat."""

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._model = None

    def load(self) -> None:
        """Load the GGUF model with Metal GPU offloading."""
        if not self._config.llm_model:
            raise RuntimeError("No LLM model path configured. Set models.llm_model in config.")

        from llama_cpp import Llama

        model_path = str(Path(self._config.llm_model).expanduser())
        with measure("llm.load", model=Path(model_path).name):
            self._model = Llama(
                model_path=model_path,
                n_gpu_layers=self._config.llm_n_gpu_layers,
                n_ctx=self._config.llm_context_length,
                verbose=False,
            )

    def generate(self, prompt: str, system_prompt: str = "") -> str:
        """Generate a response for the given prompt."""
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        with measure("llm.generate") as m:
            response = self._model.create_chat_completion(
                messages=messages,
                max_tokens=512,
                temperature=0.7,
            )
            usage = response.get("usage") or {}
            m["in_tok"] = usage.get("prompt_tokens", "?")
            m["out_tok"] = usage.get("completion_tokens", "?")
        return response["choices"][0]["message"]["content"]

    def generate_stream(self, prompt: str, system_prompt: str = "") -> Iterator[str]:
        """Stream response tokens for real-time TTS."""
        if self._model is None:
            raise RuntimeError("Model not loaded. Call load() first.")

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        stream = self._model.create_chat_completion(
            messages=messages,
            max_tokens=512,
            temperature=0.7,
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
                f"out_tok={out_tokens} ttft={ttft} tok/s={tps}"
            )

    @property
    def is_loaded(self) -> bool:
        return self._model is not None
