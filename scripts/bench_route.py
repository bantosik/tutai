"""Eval harness for memo routing: can a small model decide where a voice
memo goes, or does routing have to escalate to the 32B?

The answer is load-bearing. Background work that stays on
`llm_intent_fast_model` never forces a model swap in oMLX, so it never
evicts the 32B out from under an interactive voice command. If routing
needs the 32B, background triage and foreground dispatch start competing
for one resident model and the concurrency design gets much harder.
Measure before building on it.

Two stages, mirroring /intent_fast because it is the same shape of
problem:

    A  keep | noise      is there an idea here at all
    B  <vault> | none    where does it go

Stage B is deliberately allowed to answer `none`. A memo with no home is
not a classifier failure; it is the corpus telling you a vault is
missing, and a routing eval that cannot express that would launder the
finding away.

Vaults come from `config.yaml` (`AppConfig.vaults`) — the same registry
production routes against, so the eval cannot pass by measuring a list
nobody uses. A vault with no description is skipped rather than offered
as a bare label: an undescribed option is not a classification choice,
it is a way for the model to stop classifying (see docs/routing-eval.md).

Bring your own data: voice memos are personal, so neither transcripts nor
labels are in this repo. Transcripts are ~/VoiceMemoTranscripts/<file>.json,
each with a "text" key. Labels default to
~/.local/share/tutai/eval/route_labels.json (or pass --labels):

    {"cases": [{"file": "<transcript name without .json>", "keep": true,
                "vault": "<vault name, or none>", "note": "why"}]}

Usage:
    uv run python scripts/bench_route.py
    uv run python scripts/bench_route.py --models gemma-4-e4b-it-4bit,Qwen2.5-32B-Instruct-4bit
    uv run python scripts/bench_route.py --json results.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from tutai.config import load_config
from tutai.llm_remote import NO_THINKING, resolve_llm_backend

LABELS = Path("~/.local/share/tutai/eval/route_labels.json").expanduser()
TRANSCRIPTS = Path("~/VoiceMemoTranscripts").expanduser()

# Whisper on a long recording produces plenty of text; the decision is
# made from the opening. Truncating keeps the prompt cheap and, more to
# the point, keeps every case in the same size band so latency numbers
# compare.
MAX_CHARS = 1500

KEEP_LABELS = ["keep", "noise"]

STAGE_A_SYSTEM = """You classify voice memo transcripts.

Answer "keep" if the transcript contains an idea, an observation, a plan,
a set of notes, or anything the speaker would want to find again.

Answer "noise" if it is none of those: speech recognition artefacts on
silence, repeated meaningless syllables, a truncated fragment with no
content, a test recording, or a recording of an event or conversation
rather than a thought.

Answer with one word."""

STAGE_B_SYSTEM = """You route a voice memo to the notes vault where it belongs.

Vaults:
{vaults}

Answer with the vault name if the memo's subject clearly belongs to that
vault's stated interests. Answer "none" if no vault covers it. "none" is
the correct answer far more often than not — do not stretch a memo to fit
a vault it only loosely resembles."""


def load_vaults() -> dict[str, str]:
    """Configured vaults that can actually be routed into: present on disk
    and carrying a description. Both conditions are checked rather than
    assumed — a path that has moved and a vault nobody has described are
    the two ways this list silently goes wrong."""
    out: dict[str, str] = {}
    for vault in load_config().vaults:
        if not vault.exists():
            print(f"skip vault {vault.name}: {vault.resolved_path} not found", file=sys.stderr)
            continue
        desc = vault.describe()
        if not desc:
            print(f"skip vault {vault.name}: no description", file=sys.stderr)
            continue
        out[vault.name] = desc
    return out


def load_cases(labels: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    spec = json.loads(labels.read_text(encoding="utf-8"))
    vaults = load_vaults()
    cases = []
    for case in spec["cases"]:
        path = TRANSCRIPTS / f"{case['file']}.json"
        try:
            text = str(json.loads(path.read_text(encoding="utf-8")).get("text", "")).strip()
        except OSError as exc:
            print(f"skip {case['file']}: {exc}", file=sys.stderr)
            continue
        cases.append({**case, "text": text[:MAX_CHARS]})
    return vaults, cases


def _choice(
    client: httpx.Client, url: str, key: str, model: str,
    system: str, user: str, options: list[str],
) -> tuple[str, float]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "max_tokens": 16,
        "temperature": 0.0,
        "structured_outputs": {"choice": options},
        "chat_template_kwargs": NO_THINKING,
    }
    t0 = time.monotonic()
    r = client.post(f"{url.rstrip('/')}/v1/chat/completions", json=body, headers=headers)
    r.raise_for_status()
    ms = (time.monotonic() - t0) * 1000.0
    raw = r.json()["choices"][0]["message"]["content"]
    for token in ("<end_of_turn>", "<|im_end|>", "<eos>", "</s>"):
        raw = raw.replace(token, "")
    return raw.strip(), ms


def run_model(model: str, vaults: dict[str, str], cases: list[dict[str, Any]]) -> dict[str, Any]:
    ep = resolve_llm_backend(load_config().models)
    vault_block = "\n".join(f"- {name}: {desc}" for name, desc in vaults.items())
    stage_b_system = STAGE_B_SYSTEM.format(vaults=vault_block)
    options_b = [*vaults.keys(), "none"]

    rows, lat_a, lat_b = [], [], []
    with httpx.Client(timeout=120.0) as client:
        for case in cases:
            got_a, ms_a = _choice(client, ep.url, ep.api_key, model,
                                  STAGE_A_SYSTEM, case["text"], KEEP_LABELS)
            lat_a.append(ms_a)
            # Stage B only runs on what stage A kept — that is the whole
            # point of a cheap gate, and scoring B on memos the pipeline
            # would never route to begin with would flatter it.
            got_b, ms_b = ("none", 0.0)
            if got_a == "keep":
                got_b, ms_b = _choice(client, ep.url, ep.api_key, model,
                                      stage_b_system, case["text"], options_b)
                lat_b.append(ms_b)
            rows.append({
                "file": case["file"], "note": case.get("note", ""),
                "want_keep": "keep" if case["keep"] else "noise", "got_keep": got_a,
                "want_vault": case["vault"], "got_vault": got_b,
            })
    return {"model": model, "rows": rows,
            "lat_a": _stats(lat_a), "lat_b": _stats(lat_b)}


def _stats(xs: list[float]) -> dict[str, float]:
    if not xs:
        return {"n": 0, "p50": 0.0, "p95": 0.0}
    s = sorted(xs)
    return {"n": len(s), "p50": s[len(s) // 2],
            "p95": s[min(len(s) - 1, int(len(s) * 0.95))],
            "mean": statistics.fmean(s)}


def report(results: list[dict[str, Any]]) -> None:
    for res in results:
        rows = res["rows"]
        n = len(rows)
        a_ok = sum(r["want_keep"] == r["got_keep"] for r in rows)
        # Routing accuracy is scored only where the gate agreed with the
        # oracle. A memo the gate wrongly dropped is already counted as a
        # stage-A miss; counting it twice would hide which stage is weak.
        routed = [r for r in rows if r["want_keep"] == r["got_keep"] == "keep"]
        b_ok = sum(r["want_vault"] == r["got_vault"] for r in routed)

        # The rare class is what matters: a router that always says "none"
        # scores well on this corpus and is worth nothing.
        homed = [r for r in rows if r["want_vault"] != "none"]
        hit = sum(r["got_vault"] == r["want_vault"] for r in homed)
        false_home = sum(
            r["got_vault"] not in ("none", r["want_vault"]) for r in rows
        )

        print(f"\n══ {res['model']} ══")
        print(f"  stage A  keep/noise      {a_ok}/{n} = {a_ok / n:.0%}"
              f"   p50 {res['lat_a']['p50']:.0f}ms  p95 {res['lat_a']['p95']:.0f}ms")
        if routed:
            print(f"  stage B  vault          {b_ok}/{len(routed)} = {b_ok / len(routed):.0%}"
                  f"   p50 {res['lat_b']['p50']:.0f}ms  p95 {res['lat_b']['p95']:.0f}ms")
        print(f"  of {len(homed)} memos that DO have a vault, found {hit}")
        print(f"  memos sent to a vault that should not have been: {false_home}")

        print("\n  disagreements:")
        any_bad = False
        for r in rows:
            bad_a = r["want_keep"] != r["got_keep"]
            bad_b = r["want_keep"] == r["got_keep"] == "keep" and r["want_vault"] != r["got_vault"]
            if not (bad_a or bad_b):
                continue
            any_bad = True
            marks = []
            if bad_a:
                marks.append(f"gate want={r['want_keep']} got={r['got_keep']}")
            if bad_b:
                marks.append(f"vault want={r['want_vault']} got={r['got_vault']}")
            print(f"    {r['file']}  {' | '.join(marks)}")
            print(f"      ({r['note']})")
        if not any_bad:
            print("    none")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    cfg = load_config().models
    ap.add_argument("--models", default=cfg.llm_intent_fast_model,
                    help="comma-separated model ids to compare")
    ap.add_argument("--json", help="write full results here")
    ap.add_argument("--labels", type=Path, default=LABELS,
                    help="your labelled memos, as JSON (format above)")
    args = ap.parse_args()

    if not args.labels.is_file():
        print(f"no labels at {args.labels} — see --help for the format", file=sys.stderr)
        return 1
    vaults, cases = load_cases(args.labels)
    if not cases:
        print("no cases loaded — is ~/VoiceMemoTranscripts populated?", file=sys.stderr)
        return 1
    print(f"{len(cases)} cases · {len(vaults)} vaults · truncated to {MAX_CHARS} chars")

    results = [run_model(m.strip(), vaults, cases)
               for m in args.models.split(",") if m.strip()]
    report(results)
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1, ensure_ascii=False),
                                   encoding="utf-8")
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
