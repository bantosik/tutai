"""Resolve a spoken app name against the apps actually installed — hybrid.

Two selectors, cheapest first:

1. **Embedding head** — bge-m3 (ONNX, in-process) embeds the spoken name; a
   logistic regression trained on `app_examples.yaml` plus every installed
   app's own bundle name picks an app or an explicit NONE. ~25ms.
2. **gemma `choice`** (`llm_intent_fast_model`) over the installed list,
   constrained by oMLX to answer an installed name or NONE. ~800ms.

The head answers when its probability clears `app_select_threshold`; below
that the case goes to gemma. That split was measured, not guessed — on 77
cases (every app name `events.jsonl` had logged, plus held-out phrasings and
negatives) the hybrid got 72 right with no wrong app opened and called gemma
for 20, against gemma alone at 63 with five wrong apps (`CLOD` → "Claude Code
URL Handler", `pajczarma` → Calculator). A wrong app is worse than a miss: a
miss says so, a wrong app has to be closed.

The threshold is on a probability, not on cosine similarity, deliberately.
Raw nearest-neighbour similarity is badly calibrated for this: every short
phrase is ~0.6 similar to *some* app ("the door" → Weather 0.69), so a
cosine threshold that admits real matches also opened an app for 12 of 15
non-apps. The trained NONE class is what makes "not an app" expressible.

Both selectors run in the server (`POST /apps/select`); the 2.3GB encoder is
not something the menu-bar process should hold. `select_app_llm` also runs
in the menu bar as the fallback when the server is unreachable.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("tutai.app_select")

NONE = "NONE"

APP_DIRS = (
    "/Applications",
    "/Applications/Utilities",
    "/System/Applications",
    "/System/Applications/Utilities",
    "~/Applications",
)

EXAMPLES_PATH = Path(__file__).with_name("app_examples.yaml")
USER_EXAMPLES_PATH = Path("~/.config/tutai/app_examples.yaml").expanduser()


def installed_apps() -> dict[str, str]:
    """Map app name (bundle basename, no .app) → full bundle path for every
    installed app. Sorted by name so the LLM prompt is byte-identical across
    calls, letting the inference server reuse its prefix KV cache. On name
    collisions the earlier APP_DIRS entry wins (/Applications preferred)."""
    apps: dict[str, str] = {}
    for d in APP_DIRS:
        root = Path(d).expanduser()
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.suffix == ".app" and not p.name.startswith("."):
                apps.setdefault(p.stem, str(p))
    return dict(sorted(apps.items()))


# ─── gemma `choice` ──────────────────────────────────────────────────────

_APP_SELECT_SYSTEM_TEMPLATE = """\
You match a spoken request to launch an application against the list of \
applications actually installed on this Mac. The user may speak Polish, \
English, or Spanish; the spoken name may be a translation of the real app \
name or a speech-to-text mishearing of it (e.g. "dyktofon" → VoiceMemos, \
"przeglądarka" → Safari, "kalkulator" → Calculator, "ustawienia" → System \
Settings).

Reply with EXACTLY one name from the list, or NONE if no installed \
application plausibly matches. When several names differ only by a suffix \
(e.g. "Google Chrome" and "Google Chrome 2"), prefer the plain name \
without the suffix.

Installed applications:
{app_list}"""


def select_app_llm(spoken: str, app_names: list[str]) -> str | None:
    """Ask the small LLM which installed app the user meant. The `choice`
    constraint guarantees the reply is one of the installed names or NONE.
    Returns None when no fast model is configured or the model says NONE;
    raises on transport/HTTP errors (caller degrades to `open -a`)."""
    import httpx

    from tutai.config import load_config
    from tutai.llm_remote import resolve_llm_backend, strip_chat_end_tokens
    from tutai.timing import measure

    models_config = load_config().models
    model = models_config.llm_intent_fast_model.strip()
    if not model:
        return None
    ep = resolve_llm_backend(models_config)
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    app_list = "\n".join(f"- {name}" for name in app_names)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _APP_SELECT_SYSTEM_TEMPLATE.format(app_list=app_list)},
            {"role": "user", "content": spoken},
        ],
        "max_tokens": 32,
        "temperature": 0.0,
        "structured_outputs": {"choice": [*app_names, NONE]},
    }
    with measure("open_app.select", model=model, candidates=len(app_names)) as m:
        r = httpx.post(ep.chat_url, json=body, headers=headers, timeout=15.0)
        r.raise_for_status()
        choice = strip_chat_end_tokens(r.json()["choices"][0]["message"]["content"])
        m["choice"] = choice
    logger.info("open_app LLM select: spoken=%r → %r", spoken, choice)
    return choice if choice in app_names else None


# ─── Embedding head ──────────────────────────────────────────────────────

def load_examples(
    paths: tuple[Path, ...] = (EXAMPLES_PATH, USER_EXAMPLES_PATH),
) -> tuple[dict[str, list[str]], list[str]]:
    """Merge the shipped examples with the per-machine file. Lists append;
    a missing or unparseable user file is skipped rather than taking app
    selection down — the shipped set is still a working classifier."""
    import yaml

    apps: dict[str, list[str]] = {}
    none: list[str] = []
    for path in paths:
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except FileNotFoundError:
            continue
        except Exception as exc:
            logger.warning("app examples %s unreadable, skipped: %s", path, exc)
            continue
        for name, forms in (data.get("apps") or {}).items():
            apps.setdefault(str(name), []).extend(str(f) for f in forms or [])
        none.extend(str(f) for f in data.get("none") or [])
    return apps, none


def resolve_embedder(spec: str) -> Path | None:
    """Directory holding `onnx/model.onnx` + `onnx/tokenizer.json`.

    `spec` is either such a directory or a Hugging Face repo id
    ("BAAI/bge-m3"), looked up in the HF cache. Returns None when absent:
    the selector then degrades to gemma alone rather than failing."""
    spec = spec.strip()
    if not spec:
        return None
    direct = Path(spec).expanduser()
    if (direct / "onnx" / "model.onnx").is_file():
        return direct
    if "/" in spec and not spec.startswith(("/", "~", ".")):
        cache = Path("~/.cache/huggingface/hub").expanduser() / ("models--" + spec.replace("/", "--"))
        snaps = sorted(
            (Path(p) for p in glob.glob(str(cache / "snapshots" / "*"))),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for snap in snaps:
            if (snap / "onnx" / "model.onnx").is_file():
                return snap
    return None


Encode = Callable[[list[str]], Any]  # list of texts → (n, dim) L2-normalised ndarray


def onnx_encoder(model_dir: Path) -> Encode:
    """bge-m3's dense embedding via onnxruntime: the export's own
    `sentence_embedding` output (CLS pooling), L2-normalised. Loads in
    ~2.6s; one short query encodes in ~25ms on CPU."""
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    sess = ort.InferenceSession(
        str(model_dir / "onnx" / "model.onnx"), providers=["CPUExecutionProvider"]
    )
    tok = Tokenizer.from_file(str(model_dir / "onnx" / "tokenizer.json"))
    pad = tok.token_to_id("<pad>")
    pad = 1 if pad is None else pad

    def encode(texts: list[str]) -> Any:
        out = []
        for i in range(0, len(texts), 32):
            enc = tok.encode_batch(texts[i:i + 32])
            width = max(len(e.ids) for e in enc)
            ids = np.array([e.ids + [pad] * (width - len(e.ids)) for e in enc], dtype=np.int64)
            mask = np.array(
                [[1] * len(e.ids) + [0] * (width - len(e.ids)) for e in enc], dtype=np.int64
            )
            v = np.asarray(
                sess.run(["sentence_embedding"], {"input_ids": ids, "attention_mask": mask})[0]
            )
            out.append(v / np.linalg.norm(v, axis=1, keepdims=True))
        return np.vstack(out)

    return encode


@dataclass
class Selection:
    """What the hybrid decided, and on whose word.

    `app` None with `via` "embed" or "llm" is an explicit NONE — a selector
    looked and found no installed app. `via` "error" means gemma could not
    be asked; that is *not* a NONE, and a caller may still try Spotlight."""

    app: str | None
    via: str  # "embed" | "llm" | "error"
    p: float | None = None  # head's probability for its own guess
    guess: str | None = None  # head's guess, kept when it deferred to gemma
    error: str | None = None


class AppSelector:
    """Embedding head over installed apps, deferring to gemma when unsure.

    Refits whenever the installed set or the examples change (both are
    cheap to compare); embeddings are cached per string, so a refit after
    installing one app only encodes that app's name."""

    def __init__(
        self,
        encode: Encode | None,
        threshold: float,
        examples: Callable[[], tuple[dict[str, list[str]], list[str]]] = load_examples,
    ) -> None:
        self._encode = encode
        self.threshold = threshold
        self._examples = examples
        self._cache: dict[str, Any] = {}
        self._fit_key: str | None = None
        self._clf: Any = None
        self._lock = threading.Lock()

    def _vectors(self, texts: list[str]) -> Any:
        import numpy as np

        assert self._encode is not None
        missing = [t for t in dict.fromkeys(texts) if t not in self._cache]
        if missing:
            for t, v in zip(missing, self._encode(missing)):
                self._cache[t] = v
        return np.vstack([self._cache[t] for t in texts])

    def _fit(self, app_names: list[str]) -> Any:
        from sklearn.linear_model import LogisticRegression

        apps_ex, none_ex = self._examples()
        key = hashlib.sha256(
            json.dumps([app_names, apps_ex, none_ex], sort_keys=True).encode()
        ).hexdigest()
        with self._lock:
            if key == self._fit_key:
                return self._clf
            installed = set(app_names)
            texts: list[str] = []
            labels: list[str] = []
            for name in app_names:
                texts.append(name)
                labels.append(name)
            for name, forms in apps_ex.items():
                if name in installed:  # an uninstalled app must not be a class
                    texts.extend(forms)
                    labels.extend([name] * len(forms))
            texts.extend(none_ex)
            labels.extend([NONE] * len(none_ex))
            # C=20 is what the 77-case evaluation used; the head is fitted on
            # a few hundred points, so weak regularisation is what lets one
            # example per spoken form actually move the boundary.
            clf = LogisticRegression(
                C=20,  # pyright: ignore[reportArgumentType]
                max_iter=3000,
            ).fit(self._vectors(texts), labels)
            self._clf, self._fit_key = clf, key
            return clf

    def warm(self, app_names: list[str]) -> None:
        """Encode the training set and fit, so the first spoken command does
        not pay for it."""
        if self._encode is not None:
            self._fit(app_names)

    def guess(self, spoken: str, app_names: list[str]) -> tuple[str, float]:
        """The head's answer — an app name or NONE — and its probability."""
        clf = self._fit(app_names)
        proba = clf.predict_proba(self._vectors([spoken]))[0]
        i = int(proba.argmax())
        return str(clf.classes_[i]), float(proba[i])

    def select(
        self,
        spoken: str,
        app_names: list[str],
        llm: Callable[[str, list[str]], str | None] = select_app_llm,
    ) -> Selection:
        guess: str | None = None
        p: float | None = None
        if self._encode is not None and app_names:
            try:
                guess, p = self.guess(spoken, app_names)
            except Exception as exc:
                logger.warning("embedding head failed, deferring to gemma: %s", exc)
            else:
                # A confident NONE is an answer too: "drzwi" goes no further.
                if p >= self.threshold:
                    return Selection(app=None if guess == NONE else guess, via="embed", p=p, guess=guess)
        try:
            chosen = llm(spoken, app_names)
        except Exception as exc:
            return Selection(app=None, via="error", p=p, guess=guess, error=str(exc))
        return Selection(app=chosen, via="llm", p=p, guess=guess)
