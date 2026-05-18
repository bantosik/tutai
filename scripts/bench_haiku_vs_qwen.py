"""Side-by-side comparison: Claude Haiku 4.5 vs local Qwen 32B on real
LocalAI skill prompts.

Goal: decide whether Haiku is a viable cloud backend for user-facing
skills (translate, rephrase, summarize, fix-grammar, explain-error, ask,
reply) before wiring it into the dispatcher. We send identical prompts
to both backends and report:

  - latency (cold + 2 warm runs, p50)
  - output token / char count
  - actual output text (printed side-by-side, manual judgment)
  - basic instruction-adherence checks per case (no preamble, expected
    language, length bound, etc.)

Qwen comes from oMLX/llama-server via `resolve_llm_backend` — same
endpoint the live dispatcher uses, no model swap.

Haiku comes from Anthropic's Messages API via httpx (no SDK dep).
Default model: claude-haiku-4-5 (latest Haiku).

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    uv run python scripts/bench_haiku_vs_qwen.py
    uv run python scripts/bench_haiku_vs_qwen.py --case translate_pl_to_en
    uv run python scripts/bench_haiku_vs_qwen.py --runs 3
    uv run python scripts/bench_haiku_vs_qwen.py --json results.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from localai.config import load_config
from localai.llm_remote import resolve_llm_backend


HAIKU_MODEL_DEFAULT = "claude-haiku-4-5"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

# Real skill prompt bodies, lifted from src/localai/skills_builtin/*.md and
# rendered with concrete inputs (so the models see exactly what dispatch
# would feed them). We keep these inline rather than re-reading the markdown
# files so a skill edit doesn't silently change the bench baseline.

CASES: list[dict[str, Any]] = [
    {
        "id": "translate_pl_to_en",
        "skill": "translate",
        "transcript": "przetłumacz to na angielski",
        "clipboard": "Czy możemy się spotkać w piątek o 15? Mam jeszcze pytania do umowy.",
        "checks": {
            "language": "en",
            "max_chars": 200,
            "no_preamble": True,
            "no_quotes_wrap": True,
        },
    },
    {
        "id": "translate_en_to_pl",
        "skill": "translate",
        "transcript": "translate this",
        "clipboard": "I'd like to push the meeting to next Tuesday — does that work for you?",
        "checks": {
            "language": "pl",
            "max_chars": 200,
            "no_preamble": True,
        },
    },
    {
        "id": "rephrase_more_formal",
        "skill": "rephrase",
        "transcript": "bardziej formalnie",
        "clipboard": "Hej, no nie wyjdzie mi na piątek. Może w przyszłym tygodniu?",
        "checks": {
            "language": "pl",
            "max_chars": 400,
            "no_preamble": True,
        },
    },
    {
        "id": "fix_grammar_pl",
        "skill": "fix-grammar",
        "transcript": "",
        "clipboard": "ja wczoraj poszedłem do sklep i kupić chleba ale niemiałem pieniędzy",
        "checks": {
            "language": "pl",
            "max_chars": 300,
            "no_preamble": True,
        },
    },
    {
        "id": "summarize_article",
        "skill": "summarize-clipboard",
        "transcript": "podsumuj to",
        "clipboard": (
            "Apple ogłosiło dziś nową wersję chipa M5, opartą na 2-nanometrowym procesie "
            "TSMC. Według Apple wydajność CPU wzrasta o 22% względem M4, a GPU o 35%. "
            "Najważniejsza zmiana dotyczy Neural Engine — 38 TOPS, niemal dwukrotnie "
            "więcej niż w M4. Apple zapowiada że pierwsze MacBooki z M5 trafią do "
            "sprzedaży w listopadzie 2026, w cenie startowej 1599 USD za 14-calowy "
            "model bazowy. Akcjonariusze przyjęli zapowiedź neutralnie — kurs Apple "
            "spadł o 0.8% w handlu posesyjnym."
        ),
        "checks": {
            "language": "pl",
            "min_chars": 150,
            "max_chars": 700,
            "no_preamble": True,
            "must_contain": ["M5"],
        },
    },
    {
        "id": "explain_error_python",
        "skill": "explain-error",
        "transcript": "",
        "clipboard": (
            'Traceback (most recent call last):\n'
            '  File "app.py", line 42, in process\n'
            '    result = data["users"][0]["email"]\n'
            'TypeError: list indices must be integer or slice, not str'
        ),
        "checks": {
            "language": "pl",
            "min_chars": 100,
            "max_chars": 700,
            "no_preamble": True,
        },
    },
    {
        "id": "ask_calculation",
        "skill": "ask",
        "transcript": "ile to 15 procent z 230",
        "clipboard": "",
        "checks": {
            "max_chars": 200,
            "no_preamble": True,
            "must_contain": ["34.5"],
        },
    },
    {
        "id": "ask_factual",
        "skill": "ask",
        "transcript": "kiedy zmarł Albert Einstein",
        "clipboard": "",
        "checks": {
            "language": "pl",
            "max_chars": 200,
            "no_preamble": True,
            "must_contain": ["1955"],
        },
    },
    {
        "id": "ask_mini_translation",
        "skill": "ask",
        "transcript": "jak po hiszpańsku dziękuję",
        "clipboard": "",
        "checks": {
            "max_chars": 100,
            "no_preamble": True,
            "must_contain_any": ["gracias", "Gracias"],
        },
    },
    {
        "id": "reply_mail_formal",
        "skill": "reply",
        "transcript": "potwierdź że dotrę i zaproponuj że mogę przygotować slajdy",
        "clipboard": (
            "From: Anna Kowalska <anna@firma.pl>\n"
            "Subject: Spotkanie zarządu — czwartek 14:00\n\n"
            "Dzień dobry,\n\n"
            "Czy mógłbyś dołączyć do spotkania zarządu w czwartek o 14:00? "
            "Omawiamy budżet na Q3 i przydałby się Twój głos przy temacie marketingu.\n\n"
            "Pozdrawiam,\nAnna"
        ),
        "frontmost": "Mail",
        "checks": {
            "language": "pl",
            "min_chars": 100,
            "max_chars": 800,
            "no_preamble": True,
        },
    },
    {
        "id": "reply_slack_casual",
        "skill": "reply",
        "transcript": "podziękuj i powiedz że dorzucę swój feedback do końca dnia",
        "clipboard": "Marek: hej, podrzucam draft propozycji. Daj znać co myślisz, najlepiej do jutra rana.",
        "frontmost": "Slack",
        "checks": {
            "language": "pl",
            "max_chars": 250,
            "no_preamble": True,
        },
    },
]


# Skill prompt bodies (the "{transcript}/{clipboard}/{frontmost}" templates
# from skills_builtin/*.md). Kept inline so the bench is self-contained and
# obvious — change a skill body, manually re-sync here.

SKILL_TEMPLATES: dict[str, str] = {
    "translate": """Jesteś tłumaczem PL ↔ EN. Otrzymujesz GŁOS użytkownika i tekst ze SCHOWKA.

GŁOS: {transcript}

SCHOWEK:
{clipboard}

Reguły:
- Jeśli GŁOS zawiera „na angielski" / „to English" → wynik po angielsku.
- Jeśli GŁOS zawiera „na polski" / „to Polish" → wynik po polsku.
- Inaczej: wykryj język SCHOWKA i przetłumacz na drugi (PL → EN albo EN → PL).
- Jeśli SCHOWEK pusty, przetłumacz tekst który występuje w GŁOSIE po słowie „przetłumacz".
- Zachowaj rejestr (formal/informal), ton, interpunkcję.
- Zwróć **wyłącznie** przetłumaczony tekst — bez wstępu, cudzysłowów, komentarza.
""",
    "rephrase": """Przepisujesz tekst ze schowka według instrukcji z głosu.

GŁOS UŻYTKOWNIKA: {transcript}

TEKST DO PRZEPISANIA:
{clipboard}

Reguły:
- Wykryj modyfikator stylu w GŁOSIE: „krócej" / „dłużej" / „bardziej formalnie" / „bardziej casual" / „prościej" / „bez żargonu" / itp.
- Jeśli brak modyfikatora — przepisz w naturalnym, klarownym stylu zachowując sens i ton.
- Zachowaj język oryginału (polski → polski, angielski → angielski).
- Nie dodawaj wstępu ani komentarza. Zwróć **wyłącznie** przepisaną wersję.
""",
    "fix-grammar": """Poprawiasz gramatykę i ortografię tekstu, **zachowując** styl, ton i intencję
autora. Nie przepisujesz, nie skracasz, nie zmieniasz znaczenia.

TEKST DO POPRAWIENIA:
{clipboard}

Reguły:
- Jeśli tekst jest po polsku — popraw po polsku. Jeśli po angielsku — po angielsku.
- Popraw: literówki, błędy ortograficzne, błędy gramatyczne, brakującą interpunkcję,
  niepoprawne formy fleksyjne, kolejność wyrazów jeśli rażąco błędna.
- NIE zmieniaj: stylu, długości zdań, doboru słownictwa, kolejności argumentów,
  tonu, slangu jeśli był celowy.
- Jeśli tekst jest poprawny — zwróć go bez zmian.
- Zwróć **wyłącznie** poprawiony tekst, bez listy zmian, bez komentarza.
""",
    "summarize-clipboard": """Streszczasz tekst ze schowka.

GŁOS: {transcript}

TEKST:
{clipboard}

Reguły:
- 3-5 zdań po polsku, zachowaj kluczowe liczby, nazwiska i daty.
- Wykryj domenę tekstu (artykuł / kod / email / rozmowa) i dostosuj poziom szczegółowości.
- Bez wstępu typu „Tekst dotyczy..." — od razu konkret.
- Jeśli SCHOWEK jest pusty albo bardzo krótki, odpowiedz „Schowek pusty albo za krótki do streszczenia."
- Zwróć **wyłącznie** streszczenie.
""",
    "explain-error": """Diagnozujesz błąd / stack trace / log linijki ze schowka.

ZAWARTOŚĆ SCHOWKA:
{clipboard}

Format odpowiedzi (po polsku, max 3-4 zdania):
1. **Diagnoza** — jedno zdanie: co konkretnie się zepsuło i dlaczego.
2. **Sugerowana naprawa** — jedno-dwa zdania: co zrobić żeby to poszło.
3. **(opcjonalnie)** Jedna linijka „Uwaga:" jeśli to symptom czegoś większego (race condition, memory leak, security issue) i warto to oznaczyć.

Reguły:
- Bez gadania na okrągło. Konkret, nie tutorial.
- Jeśli SCHOWEK nie wygląda jak błąd/log/exception — odpowiedz „To nie wygląda na błąd. Skopiuj stack trace albo komunikat błędu i powtórz."
- Zwróć **wyłącznie** odpowiedź według formatu, bez wstępu.
""",
    "ask": """Odpowiadasz krótko i konkretnie na jednorazowe pytanie użytkownika.

PYTANIE: {transcript}

Reguły:
- Odpowiedz w tym samym języku, w którym zadano pytanie (PL → PL, EN → EN).
- Pytanie faktualne (data, liczba, fakt, definicja) — 1-2 zdania, sam konkret.
- Przeliczenie / kalkulacja — wynik + jednostka, bez gadania (np. „200 lb = 90.7 kg", „15% z 230 = 34.5").
- „Jak po angielsku/hiszpańsku/... X" — sama fraza w docelowym języku, bez wstępu.
- Krótkie wyjaśnienie pojęcia / rekomendacja — max 3-4 zdania.
- Pytanie subiektywne — krótka odpowiedź + jedno-zdaniowe uzasadnienie.
- Jeśli nie wiesz — powiedz wprost „nie wiem". NIE zmyślaj liczb, dat, nazwisk.
- Bez wstępu typu „Świetne pytanie" / „Oczywiście" / „Wedle życzenia". Od razu odpowiedź.
- Maks ~200 znaków dla faktów, do ~500 dla wyjaśnień.
- Zwróć **wyłącznie** odpowiedź, zero metakomentarza.
""",
    "reply": """Tworzysz draft odpowiedzi na wiadomość ze schowka. Zwracasz **wyłącznie** sam tekst odpowiedzi — bez wstępu, bez „Oto draft:", bez cudzysłowów.

INTENCJA UŻYTKOWNIKA (czego chce w odpowiedzi): {transcript}

WIADOMOŚĆ DO ODPOWIEDZI (ze schowka):
{clipboard}

APLIKACJA NA PIERWSZYM PLANIE: {frontmost}

Reguły tonu (na podstawie aplikacji):
- Mail / Outlook / Apple Mail / Spark / Airmail → formalny lub półformalny: pełne zdania, powitanie + pożegnanie jeśli wątek tego wymaga, podpis pomijasz.
- Slack / Discord / Messages / iMessage / WhatsApp / Signal / Telegram → krótko i casual: bez powitań/pożegnań, bez „Hej, mam nadzieję że…", od razu treść.
- LinkedIn → półformalny, krótszy niż mail, profesjonalny.
- Nieznana / inna aplikacja → neutralny, klarowny ton, bez nadmiernej formalności.

Reguły treści:
- Język odpowiedzi = język wiadomości w schowku. Wyjątek: jeśli INTENCJA mówi „po angielsku" / „in English" / „po polsku" — użyj wskazanego języka.
- Realizuj INTENCJĘ użytkownika dosłownie (zgoda → potwierdź, odmowa → grzeczna odmowa, propozycja terminu → zaproponuj). NIE wymyślaj treści, której użytkownik nie zażyczył.
- NIE wymyślaj konkretów (dat, godzin, kwot, nazwisk, miejsc) których nie ma ani w INTENCJI, ani w WIADOMOŚCI. Jeśli intencja wymaga konkretu którego brak — zostaw `[___]` jako placeholder do uzupełnienia.
- Jeśli SCHOWEK jest pusty albo nie wygląda na wiadomość/wątek — zwróć dokładnie: „Schowek nie zawiera wiadomości do odpowiedzi."
- Maks ~600 znaków dla maila, ~200 dla casual.

Zwróć **wyłącznie** sam draft odpowiedzi.
""",
}


def render_prompt(case: dict[str, Any]) -> str:
    """Apply {transcript}/{clipboard}/{frontmost} substitution exactly the
    way `_handle_llm_skill` does it in pipeline.py — string .replace, no
    .format (so the curly braces inside skill bodies don't blow up)."""
    template = SKILL_TEMPLATES[case["skill"]]
    out = template
    for k in ("transcript", "clipboard", "frontmost"):
        if k in case:
            out = out.replace("{" + k + "}", str(case[k]))
    return out


# ── Backend callers ──────────────────────────────────────────────────────


def call_qwen(
    prompt: str,
    max_tokens: int = 700,
    local_model: str | None = None,
    no_think: bool = False,
) -> tuple[str, dict]:
    """Send prompt to local Qwen via the same endpoint the live dispatcher
    uses (resolve_llm_backend → /v1/chat/completions). Returns (text, meta).
    If `local_model` is set, that model id is sent instead of whatever
    resolve_llm_backend picked — useful for benching a different local
    model (Qwen3-A3B, gemma, 3B variants) without touching config.yaml.
    If `no_think=True`, appends Qwen3's native `/no_think` directive to
    the user message — suppresses chain-of-thought generation on Qwen3-
    series reasoning models (no-op text for Qwen2.5/gemma/non-reasoners)."""
    cfg = load_config()
    ep = resolve_llm_backend(cfg.models)
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    model_id = local_model or ep.model or cfg.models.llm_remote_model
    user_content = prompt + "\n\n/no_think" if no_think else prompt
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": user_content}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    chat_url = f"{ep.url.rstrip('/')}/v1/chat/completions"
    t0 = time.perf_counter()
    with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)) as c:
        r = c.post(chat_url, json=body, headers=headers)
        r.raise_for_status()
        data = r.json()
    elapsed = time.perf_counter() - t0
    text = data["choices"][0]["message"]["content"]
    usage = data.get("usage") or {}
    return text, {
        "latency_s": elapsed,
        "in_tok": usage.get("prompt_tokens"),
        "out_tok": usage.get("completion_tokens"),
    }


def call_haiku(prompt: str, model: str, max_tokens: int = 700) -> tuple[str, dict]:
    """Send prompt to Anthropic Messages API. Returns (text, meta)."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. "
            "Get a key from https://console.anthropic.com/ and `export ANTHROPIC_API_KEY=sk-ant-...`"
        )
    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "Content-Type": "application/json",
    }
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "messages": [{"role": "user", "content": prompt}],
    }
    t0 = time.perf_counter()
    with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)) as c:
        r = c.post(ANTHROPIC_URL, json=body, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"Anthropic API {r.status_code}: {r.text[:300]}")
        data = r.json()
    elapsed = time.perf_counter() - t0
    # Anthropic returns content as list of blocks; concatenate text blocks.
    text_parts = [block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"]
    text = "".join(text_parts)
    usage = data.get("usage") or {}
    return text, {
        "latency_s": elapsed,
        "in_tok": usage.get("input_tokens"),
        "out_tok": usage.get("output_tokens"),
        "stop": data.get("stop_reason"),
    }


# ── Adherence checks ────────────────────────────────────────────────────


_PL_LETTERS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_PREAMBLE_PATTERNS = [
    "oto ", "here is", "here's", "sure,", "of course", "certainly",
    "świetne pytanie", "oczywiście", "wedle życzenia",
    "draft odpowiedzi", "tłumaczenie:",
]


def detect_language(text: str) -> str:
    """Crude PL/EN heuristic: any Polish diacritics → pl; otherwise en."""
    if any(ch in _PL_LETTERS for ch in text):
        return "pl"
    return "en"


def run_checks(text: str, checks: dict[str, Any]) -> dict[str, bool]:
    """Run the case's declared assertions. Returns {check_name: passed}.
    Any False means the model violated an instruction the prompt explicitly
    set — surfaces obvious regressions without manual reading."""
    results: dict[str, bool] = {}
    if "language" in checks:
        results["language"] = detect_language(text) == checks["language"]
    if "max_chars" in checks:
        results["max_chars"] = len(text) <= checks["max_chars"]
    if "min_chars" in checks:
        results["min_chars"] = len(text) >= checks["min_chars"]
    if checks.get("no_preamble"):
        first200 = text[:200].lower()
        results["no_preamble"] = not any(p in first200 for p in _PREAMBLE_PATTERNS)
    if checks.get("no_quotes_wrap"):
        stripped = text.strip()
        results["no_quotes_wrap"] = not (
            (stripped.startswith('"') and stripped.endswith('"'))
            or (stripped.startswith("'") and stripped.endswith("'"))
        )
    if "must_contain" in checks:
        results["must_contain"] = all(s in text for s in checks["must_contain"])
    if "must_contain_any" in checks:
        results["must_contain_any"] = any(s in text for s in checks["must_contain_any"])
    return results


# ── Driver ──────────────────────────────────────────────────────────────


@dataclass
class RunResult:
    backend: str
    text: str
    latencies: list[float] = field(default_factory=list)
    in_tok: int | None = None
    out_tok: int | None = None
    error: str | None = None
    checks: dict[str, bool] = field(default_factory=dict)

    @property
    def p50_s(self) -> float:
        return statistics.median(self.latencies) if self.latencies else 0.0


def run_case(
    case: dict[str, Any],
    runs: int,
    haiku_model: str,
    local_model: str | None,
    no_think: bool,
    skip_qwen: bool,
    skip_haiku: bool,
) -> dict[str, RunResult]:
    prompt = render_prompt(case)
    out: dict[str, RunResult] = {}

    callers: list[tuple[str, Callable[[], tuple[str, dict]]]] = []
    if not skip_qwen:
        callers.append(("qwen", lambda: call_qwen(prompt, local_model=local_model, no_think=no_think)))
    if not skip_haiku:
        callers.append(("haiku", lambda: call_haiku(prompt, haiku_model)))

    for name, fn in callers:
        rr = RunResult(backend=name, text="")
        try:
            # Warmup call (not measured) — both backends benefit from prompt
            # cache / KV warmup; an unwarmed first run skews comparison.
            text, meta = fn()
            rr.text = text
            rr.in_tok = meta.get("in_tok")
            rr.out_tok = meta.get("out_tok")
            # Measured runs.
            for _ in range(runs):
                text, meta = fn()
                rr.latencies.append(meta["latency_s"])
                rr.text = text  # last response wins; deterministic at temp=0
                rr.in_tok = meta.get("in_tok") or rr.in_tok
                rr.out_tok = meta.get("out_tok") or rr.out_tok
            rr.checks = run_checks(rr.text, case.get("checks", {}))
        except Exception as exc:
            rr.error = f"{type(exc).__name__}: {exc}"
        out[name] = rr

    return out


def fmt_check_summary(checks: dict[str, bool]) -> str:
    if not checks:
        return ""
    fails = [k for k, ok in checks.items() if not ok]
    if not fails:
        return f"checks: {len(checks)}/{len(checks)} ✓"
    return f"checks: {len(checks) - len(fails)}/{len(checks)} ✓  FAIL={','.join(fails)}"


def print_case_report(case: dict, results: dict[str, RunResult]) -> None:
    print()
    print("=" * 78)
    print(f"CASE: {case['id']}  (skill={case['skill']})")
    print("=" * 78)
    if case.get("transcript"):
        print(f"  transcript: {case['transcript']!r}")
    if case.get("clipboard"):
        cp = case["clipboard"]
        cp_short = (cp[:120] + "…") if len(cp) > 120 else cp
        print(f"  clipboard:  {cp_short!r}")
    if case.get("frontmost"):
        print(f"  frontmost:  {case['frontmost']!r}")
    for name in ("qwen", "haiku"):
        rr = results.get(name)
        if rr is None:
            continue
        print()
        if rr.error:
            print(f"--- {name} (FAILED) ---")
            print(f"  {rr.error}")
            continue
        print(
            f"--- {name}  "
            f"p50={rr.p50_s * 1000:.0f}ms  "
            f"in_tok={rr.in_tok}  out_tok={rr.out_tok}  chars={len(rr.text)}  "
            f"{fmt_check_summary(rr.checks)}"
        )
        for line in rr.text.strip().splitlines() or [""]:
            print(f"  | {line}")


def print_summary(per_case: list[tuple[dict, dict[str, RunResult]]]) -> None:
    print()
    print("=" * 78)
    print("SUMMARY")
    print("=" * 78)
    header = f"{'case':30s} {'qwen p50':>10s} {'haiku p50':>10s} {'qwen ✓':>8s} {'haiku ✓':>8s}"
    print(header)
    print("-" * 78)
    for case, results in per_case:
        q = results.get("qwen")
        h = results.get("haiku")
        q_lat = f"{q.p50_s * 1000:.0f}ms" if q and not q.error else "—"
        h_lat = f"{h.p50_s * 1000:.0f}ms" if h and not h.error else "—"
        q_chk = (
            f"{sum(q.checks.values())}/{len(q.checks)}"
            if q and not q.error and q.checks
            else "—"
        )
        h_chk = (
            f"{sum(h.checks.values())}/{len(h.checks)}"
            if h and not h.error and h.checks
            else "—"
        )
        print(f"{case['id']:30s} {q_lat:>10s} {h_lat:>10s} {q_chk:>8s} {h_chk:>8s}")
    # Aggregate latencies for backends with at least one successful run.
    qwen_lats = [r.p50_s for _, rr in per_case for n, r in rr.items() if n == "qwen" and not r.error]
    haiku_lats = [r.p50_s for _, rr in per_case for n, r in rr.items() if n == "haiku" and not r.error]
    print("-" * 78)
    if qwen_lats:
        print(f"qwen   median p50 across cases: {statistics.median(qwen_lats) * 1000:.0f}ms ({len(qwen_lats)} cases)")
    if haiku_lats:
        print(f"haiku  median p50 across cases: {statistics.median(haiku_lats) * 1000:.0f}ms ({len(haiku_lats)} cases)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="Run a single case by id (default: all)")
    parser.add_argument("--runs", type=int, default=2, help="Measured runs per case (after 1 warmup). Default 2.")
    parser.add_argument("--haiku-model", default=HAIKU_MODEL_DEFAULT)
    parser.add_argument(
        "--local-model",
        default=None,
        help="Override the local model id sent to oMLX/llama-server. "
             "Default: whatever resolve_llm_backend picks from config.yaml. "
             "Useful for benching against a different local model without editing config "
             "(e.g. --local-model Qwen3.6-35B-A3B-4bit).",
    )
    parser.add_argument(
        "--no-think",
        action="store_true",
        help="Append `/no_think` directive to local-model prompts. "
             "Suppresses Qwen3-series chain-of-thought; no-op text for "
             "Qwen2.5/gemma. Does not affect Haiku.",
    )
    parser.add_argument("--skip-qwen", action="store_true", help="Skip Qwen calls (Haiku-only run).")
    parser.add_argument("--skip-haiku", action="store_true", help="Skip Haiku calls (Qwen-only run, useful for offline diff against a previous result).")
    parser.add_argument("--json", help="Write structured results to this path.")
    args = parser.parse_args()

    cases = CASES
    if args.case:
        cases = [c for c in CASES if c["id"] == args.case]
        if not cases:
            print(f"No case with id={args.case!r}. Available: {[c['id'] for c in CASES]}", file=sys.stderr)
            return 2

    if not args.skip_haiku and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print(
            "ANTHROPIC_API_KEY not set. Either set it or pass --skip-haiku.\n"
            "    export ANTHROPIC_API_KEY=sk-ant-...",
            file=sys.stderr,
        )
        return 2

    # Banner — prove which models the run is actually using before we burn
    # 30+ API calls. If --local-model isn't set, resolve the live config so
    # the user sees the same name the dispatcher would pick.
    resolved_local = args.local_model
    if not resolved_local and not args.skip_qwen:
        try:
            ep = resolve_llm_backend(load_config().models)
            resolved_local = ep.model
        except Exception:
            resolved_local = "(resolve failed — will error on first call)"
    no_think_label = " (no_think)" if args.no_think else ""
    print(f"qwen  = {(resolved_local + no_think_label) if not args.skip_qwen else '(skipped)'}")
    print(f"haiku = {args.haiku_model if not args.skip_haiku else '(skipped)'}")
    print(f"runs  = {args.runs} measured (after 1 warmup), {len(cases)} case(s)")

    per_case: list[tuple[dict, dict[str, RunResult]]] = []
    for c in cases:
        results = run_case(
            c, runs=args.runs, haiku_model=args.haiku_model,
            local_model=args.local_model,
            no_think=args.no_think,
            skip_qwen=args.skip_qwen, skip_haiku=args.skip_haiku,
        )
        per_case.append((c, results))
        print_case_report(c, results)

    print_summary(per_case)

    if args.json:
        payload = []
        for case, results in per_case:
            payload.append({
                "case": case["id"],
                "skill": case["skill"],
                "results": {
                    name: {
                        "text": rr.text,
                        "p50_s": rr.p50_s,
                        "latencies_s": rr.latencies,
                        "in_tok": rr.in_tok,
                        "out_tok": rr.out_tok,
                        "checks": rr.checks,
                        "error": rr.error,
                    }
                    for name, rr in results.items()
                },
            })
        with open(args.json, "w") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        print(f"\nWrote {args.json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
