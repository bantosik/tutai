"""Eval harness for the /intent_fast (small-model + structured-output) path.

Runs a labeled test set through the two-stage classifier (oMLX `choice` for
intent, `json` schema for params) on one or more candidate models, reports
label accuracy, params accuracy on the simple-intent subset, and per-call
latency (p50/p95). Hits oMLX directly so per-model comparison doesn't need
localai-server restarts.

Auth + URL: pulled from `~/.omlx/settings.json` via
[localai.llm_remote.resolve_llm_backend](src/localai/llm_remote.py).

Usage:
    uv run python scripts/bench_intent_fast.py
    uv run python scripts/bench_intent_fast.py \\
        --models Qwen2.5-1.5B-Instruct-4bit,Qwen2.5-3B-Instruct-4bit,gemma-4-e4b-it-4bit
    uv run python scripts/bench_intent_fast.py --json results.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from localai.config import load_config
from localai.intent_prompts import (
    ALL_INTENT_LABELS,
    CLASSIFIER_SYSTEM,
    PARAMS_SYSTEM_TEMPLATE,
    SIMPLE_INTENTS,
    stage_b_schema,
)
from localai.llm_remote import resolve_llm_backend


# ─── Eval cases ───────────────────────────────────────────────────────────
# (text, expected_label, expected_params). Only "simple" intents have
# their params evaluated; complex ones (calendar/reminder/etc.) are
# label-accuracy-only because the small model isn't expected to handle
# their full schemas (those escalate to /intent in production).

CASES: list[tuple[str, str, dict[str, Any]]] = [
    # ── open_app — Polish ────────────────────────────────────────────
    ("Otwórz dyktafon", "open_app", {"app_name": "Dyktafon"}),
    ("Otwórz notatki", "open_app", {"app_name": "Notatki"}),
    ("Otwórz kalendarz", "open_app", {"app_name": "Kalendarz"}),
    ("Uruchom kalkulator", "open_app", {"app_name": "Kalkulator"}),
    ("Uruchom przypomnienia", "open_app", {"app_name": "Przypomnienia"}),
    ("Włącz Spotify", "open_app", {"app_name": "Spotify"}),
    ("Otwórz pages", "open_app", {"app_name": "Pages"}),
    # ── open_app — English ───────────────────────────────────────────
    ("Open Voice Memos", "open_app", {"app_name": "Voice Memos"}),
    ("Open Messages", "open_app", {"app_name": "Messages"}),
    ("Launch Spotify", "open_app", {"app_name": "Spotify"}),
    ("Open Settings", "open_app", {"app_name": "Settings"}),
    # ── open_app — STT noise (Whisper mishearings of Polish app names) ──
    ("Otwórz nożetki", "open_app", {"app_name": "Notatki"}),
    ("Otwórz dyktofon", "open_app", {"app_name": "Dyktafon"}),
    ("Otwórz kalendaż", "open_app", {"app_name": "Kalendarz"}),
    # ── weather ─────────────────────────────────────────────────────
    ("Jaka pogoda w Warszawie", "weather", {"location": "Warszawa"}),
    ("What's the weather in London", "weather", {"location": "London"}),
    ("Pogoda na jutro", "weather", {}),
    # ── search ──────────────────────────────────────────────────────
    ("Wyszukaj buty do tanga", "search", {"query": "buty do tanga", "engine": "web"}),
    ("Search the web for tango shoes", "search", {"query": "tango shoes", "engine": "web"}),
    # ── system ──────────────────────────────────────────────────────
    ("Ścisz głośność", "system", {"setting": "volume"}),
    ("Set volume to 50", "system", {"setting": "volume"}),
    ("Włącz tryb skupienia", "system", {"setting": "focus"}),
    # ── speak ───────────────────────────────────────────────────────
    ("Powiedz dzień dobry", "speak", {"text": "dzień dobry"}),
    ("Say hello", "speak", {"text": "hello"}),
    # ── note (label-only; complex) ──────────────────────────────────
    ("Stwórz notatkę: kupić mleko, chleb, jajka", "note", {}),
    ("Make a note about the meeting", "note", {}),
    # ── reminder (label-only) ───────────────────────────────────────
    ("Przypomnij mi zadzwonić do mamy", "reminder", {}),
    ("Remind me to buy milk tomorrow", "reminder", {}),
    # ── calendar (label-only) ───────────────────────────────────────
    ("Spotkanie jutro o 14 z księgowym", "calendar", {}),
    ("Schedule a meeting tomorrow at 3pm", "calendar", {}),
    ("Dodaj do kalendarza zebranie w sobotę o 9", "calendar", {}),
    # ── message (label-only) ────────────────────────────────────────
    ("Napisz do Anny że spóźnię się 10 minut", "message", {}),
    ("Send Anna a message that I'll be late", "message", {}),
    # ── email (label-only) ──────────────────────────────────────────
    ("Wyślij email do Krzyśka z tematem urlop", "email", {}),
    # ── timer (label-only) ──────────────────────────────────────────
    ("Ustaw timer na 5 minut", "timer", {}),
    ("Set a timer for ten minutes", "timer", {}),
    # ── alarm (label-only) ──────────────────────────────────────────
    ("Obudź mnie jutro o 7", "alarm", {}),
    ("Set an alarm for 7am", "alarm", {}),
    # ── unknown / ambiguous ─────────────────────────────────────────
    ("Hmm nie wiem co powiedzieć", "unknown", {}),
]


# ─── Eval primitives ──────────────────────────────────────────────────────


@dataclass
class CaseResult:
    text: str
    expected_label: str
    actual_label: str
    label_match: bool
    expected_params: dict[str, Any]
    actual_params: dict[str, Any] | None
    params_evaluated: bool
    params_match: bool
    classify_ms: float
    params_ms: float | None
    error: str | None = None


@dataclass
class ModelReport:
    model: str
    cases: list[CaseResult] = field(default_factory=list)

    def label_acc(self) -> float:
        n = len(self.cases)
        if not n:
            return 0.0
        return sum(1 for c in self.cases if c.label_match) / n

    def params_acc(self) -> float:
        evaluated = [c for c in self.cases if c.params_evaluated]
        if not evaluated:
            return 0.0
        return sum(1 for c in evaluated if c.params_match) / len(evaluated)

    def per_intent_label_acc(self) -> dict[str, tuple[int, int]]:
        """{intent: (correct, total)}"""
        out: dict[str, list[int]] = {}
        for c in self.cases:
            stats = out.setdefault(c.expected_label, [0, 0])
            stats[1] += 1
            if c.label_match:
                stats[0] += 1
        return {k: (v[0], v[1]) for k, v in out.items()}

    def latency_summary(self) -> dict[str, dict[str, float]]:
        classify = [c.classify_ms for c in self.cases if c.error is None]
        params = [c.params_ms for c in self.cases if c.params_ms is not None]
        return {
            "classify": _stats(classify),
            "params": _stats(params),
        }

    def confusions(self) -> list[tuple[str, str, str]]:
        """(text, expected, actual) for every label miss."""
        return [(c.text, c.expected_label, c.actual_label) for c in self.cases if not c.label_match]


def _stats(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"n": 0, "p50": 0.0, "p95": 0.0, "mean": 0.0}
    s = sorted(samples)
    n = len(s)
    return {
        "n": n,
        "p50": s[n // 2],
        "p95": s[min(n - 1, int(n * 0.95))],
        "mean": statistics.mean(s),
    }


# ─── HTTP plumbing ────────────────────────────────────────────────────────


def _strip_special_tokens(s: str) -> str:
    """Some chat templates (gemma's especially) leak end-of-turn markers
    like `<eos>`, `<|im_end|>`, `<end_of_turn>` into the constrained output.
    The `choice` constraint stops on the chosen label but the model can
    still emit the model-specific stop token after it. Strip a known set."""
    out = s.strip()
    for tok in ("<eos>", "<|im_end|>", "<|endoftext|>", "<end_of_turn>", "<bos>"):
        out = out.replace(tok, "")
    return out.strip()


def _classify(client: httpx.Client, base_url: str, model: str, text: str) -> tuple[str, float]:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": CLASSIFIER_SYSTEM},
            {"role": "user", "content": text},
        ],
        "max_tokens": 8,
        "temperature": 0.0,
        "structured_outputs": {"choice": ALL_INTENT_LABELS},
    }
    t0 = time.perf_counter()
    r = client.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=body)
    dt_ms = (time.perf_counter() - t0) * 1000
    r.raise_for_status()
    label = _strip_special_tokens(r.json()["choices"][0]["message"]["content"])
    return label, dt_ms


def _extract_params(
    client: httpx.Client, base_url: str, model: str, text: str, intent: str
) -> tuple[dict[str, Any], float]:
    schema = stage_b_schema(intent)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": PARAMS_SYSTEM_TEMPLATE.format(intent=intent)},
            {"role": "user", "content": text},
        ],
        "max_tokens": 500,
        "temperature": 0.0,
        "structured_outputs": {"json": schema},
    }
    t0 = time.perf_counter()
    r = client.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=body)
    dt_ms = (time.perf_counter() - t0) * 1000
    r.raise_for_status()
    raw = r.json()["choices"][0]["message"]["content"]
    # Some models (gemma) append a chat-end token after the JSON. Use
    # raw_decode so trailing junk doesn't blow up the parse.
    payload, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    return payload, dt_ms


def _params_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    """Case-insensitive equality on string fields; exact on others. Empty
    expected dict means "don't check params" (used for label-only cases)."""
    if not expected:
        return True
    actual_params = actual.get("params", {}) if "params" in actual else actual
    for key, exp in expected.items():
        act = actual_params.get(key)
        if isinstance(exp, str) and isinstance(act, str):
            if exp.strip().lower() != act.strip().lower():
                return False
        elif exp != act:
            return False
    return True


# ─── Driver ───────────────────────────────────────────────────────────────


def run_model(
    *,
    base_url: str,
    api_key: str,
    model: str,
    cases: list[tuple[str, str, dict[str, Any]]],
    warmup: bool = True,
) -> ModelReport:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    report = ModelReport(model=model)
    with httpx.Client(timeout=60.0, headers=headers) as client:
        if warmup:
            try:
                _classify(client, base_url, model, "warmup")
            except Exception:
                pass
        for text, expected_label, expected_params in cases:
            try:
                label, classify_ms = _classify(client, base_url, model, text)
            except Exception as exc:
                report.cases.append(CaseResult(
                    text=text, expected_label=expected_label, actual_label="<error>",
                    label_match=False, expected_params=expected_params,
                    actual_params=None, params_evaluated=False, params_match=False,
                    classify_ms=0.0, params_ms=None, error=str(exc)[:200],
                ))
                continue
            label_match = label == expected_label

            actual_params: dict[str, Any] | None = None
            params_ms: float | None = None
            params_evaluated = False
            params_match = True

            # Only run stage B when the (correctly classified) label is in
            # the simple set AND we have expected params to compare against.
            # This isolates "extraction quality" from "classification quality"
            # — extraction failures on a misclassified label aren't model
            # failures, they're routing failures.
            if (
                label_match
                and label in SIMPLE_INTENTS
                and label != "unknown"
                and expected_params
            ):
                try:
                    payload, params_ms = _extract_params(client, base_url, model, text, label)
                    actual_params = payload
                    params_match = _params_match(expected_params, payload)
                    params_evaluated = True
                except Exception as exc:
                    report.cases.append(CaseResult(
                        text=text, expected_label=expected_label, actual_label=label,
                        label_match=label_match, expected_params=expected_params,
                        actual_params=None, params_evaluated=True, params_match=False,
                        classify_ms=classify_ms, params_ms=None, error=str(exc)[:200],
                    ))
                    continue

            report.cases.append(CaseResult(
                text=text, expected_label=expected_label, actual_label=label,
                label_match=label_match, expected_params=expected_params,
                actual_params=actual_params, params_evaluated=params_evaluated,
                params_match=params_match, classify_ms=classify_ms, params_ms=params_ms,
            ))
    return report


def print_report(reports: list[ModelReport]) -> None:
    print()
    print("=" * 78)
    print(f"{'Model':<40} {'Label':>8} {'Params':>8} {'p50_cls':>10} {'p50_par':>10}")
    print("-" * 78)
    for r in reports:
        lat = r.latency_summary()
        print(
            f"{r.model:<40} "
            f"{r.label_acc()*100:>7.1f}% "
            f"{r.params_acc()*100:>7.1f}% "
            f"{lat['classify']['p50']:>9.0f}ms "
            f"{lat['params']['p50']:>9.0f}ms"
        )
    print("=" * 78)
    for r in reports:
        print()
        print(f"── {r.model} ──")
        print(f"  label accuracy:  {r.label_acc()*100:.1f}% ({sum(c.label_match for c in r.cases)}/{len(r.cases)})")
        if any(c.params_evaluated for c in r.cases):
            n_eval = sum(c.params_evaluated for c in r.cases)
            n_ok = sum(c.params_match for c in r.cases if c.params_evaluated)
            print(f"  params accuracy: {r.params_acc()*100:.1f}% ({n_ok}/{n_eval})")
        lat = r.latency_summary()
        print(
            f"  classify: n={lat['classify']['n']} "
            f"p50={lat['classify']['p50']:.0f}ms p95={lat['classify']['p95']:.0f}ms "
            f"mean={lat['classify']['mean']:.0f}ms"
        )
        print(
            f"  params:   n={lat['params']['n']} "
            f"p50={lat['params']['p50']:.0f}ms p95={lat['params']['p95']:.0f}ms "
            f"mean={lat['params']['mean']:.0f}ms"
        )
        print("  per-intent label accuracy:")
        for intent, (ok, total) in sorted(r.per_intent_label_acc().items()):
            print(f"    {intent:<12} {ok}/{total}")
        confs = r.confusions()
        if confs:
            print(f"  misclassifications ({len(confs)}):")
            for text, exp, act in confs:
                print(f"    [{exp:>10} → {act:<10}]  {text}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--models",
        default="Qwen2.5-1.5B-Instruct-4bit,Qwen2.5-3B-Instruct-4bit,gemma-4-e4b-it-4bit",
        help="Comma-separated oMLX model IDs to evaluate.",
    )
    p.add_argument("--json", default="", help="Optional path to dump full results as JSON.")
    p.add_argument("--no-warmup", action="store_true", help="Skip the warm-up call per model.")
    args = p.parse_args()

    cfg = load_config()
    ep = resolve_llm_backend(cfg.models)
    print(f"oMLX endpoint: {ep.url}  (source: {ep.source})", file=sys.stderr)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    print(f"Evaluating {len(models)} model(s) on {len(CASES)} cases", file=sys.stderr)

    reports: list[ModelReport] = []
    for m in models:
        print(f"  running {m}...", file=sys.stderr)
        t0 = time.monotonic()
        r = run_model(
            base_url=ep.url, api_key=ep.api_key, model=m,
            cases=CASES, warmup=not args.no_warmup,
        )
        print(f"    done in {time.monotonic()-t0:.1f}s", file=sys.stderr)
        reports.append(r)

    print_report(reports)

    if args.json:
        with open(args.json, "w") as f:
            json.dump(
                [{"model": r.model, "cases": [asdict(c) for c in r.cases]} for r in reports],
                f, ensure_ascii=False, indent=2,
            )
        print(f"\nWrote full results to {args.json}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
