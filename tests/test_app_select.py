"""open_app's hybrid selector: embedding head first, gemma when unsure.

The real encoder is bge-m3 (2.3GB) and never loads here. A character-
trigram hash stands in: it is deterministic, puts "kalkulator" near
"kalkulatora", and is all the logistic head needs to exercise the decision
logic — which is what these tests pin, not bge-m3's quality (that was
measured separately, see app_select.py).
"""

from __future__ import annotations

import zlib
from pathlib import Path

import numpy as np
import pytest
import yaml

from localai import app_select, cli_dispatch
from localai.app_select import NONE, AppSelector, load_examples, resolve_embedder

APPS = ["Calculator", "Notes", "Brave Browser"]
EXAMPLES = {
    "Calculator": ["kalkulator", "kalkulatora", "calculadora"],
    "Notes": ["notatki", "notatek", "notas"],
    "Brave Browser": ["brave", "brejw"],
    "Chess": ["szachy"],  # not installed
}
NONE_EXAMPLES = ["okno", "drzwi", "szafę", "lodówkę"]


def trigram_encode(texts: list[str]) -> np.ndarray:
    out = np.zeros((len(texts), 256))
    for row, t in enumerate(texts):
        s = f"  {t.lower()}  "
        for i in range(len(s) - 2):
            out[row, zlib.crc32(s[i:i + 3].encode()) % 256] += 1.0
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def _selector(threshold: float = 0.3, encode=trigram_encode) -> AppSelector:
    return AppSelector(encode, threshold, examples=lambda: (EXAMPLES, NONE_EXAMPLES))


def _no_llm(spoken: str, names: list[str]) -> str | None:
    raise AssertionError("gemma must not be asked when the head is confident")


def test_a_confident_head_answers_without_gemma() -> None:
    sel = _selector().select("kalkulatora", APPS, llm=_no_llm)
    assert (sel.app, sel.via) == ("Calculator", "embed")
    assert sel.p is not None and sel.p >= 0.3


def test_a_confident_none_is_an_answer_too() -> None:
    sel = _selector().select("drzwi", APPS, llm=_no_llm)
    assert (sel.app, sel.via, sel.guess) == (None, "embed", NONE)


def test_an_unsure_head_defers_to_gemma_and_keeps_its_guess() -> None:
    asked: list[str] = []

    def llm(spoken: str, names: list[str]) -> str | None:
        asked.append(spoken)
        return "Notes"

    sel = _selector(threshold=1.01).select("kalkulatora", APPS, llm=llm)
    assert asked == ["kalkulatora"]
    assert (sel.app, sel.via, sel.guess) == ("Notes", "llm", "Calculator")


def test_gemma_unreachable_is_an_error_not_a_none() -> None:
    def llm(spoken: str, names: list[str]) -> str | None:
        raise ConnectionError("oMLX down")

    sel = _selector(threshold=1.01).select("cokolwiek", APPS, llm=llm)
    assert (sel.app, sel.via) == (None, "error")
    assert sel.error and "oMLX down" in sel.error


def test_without_an_encoder_it_is_gemma_alone() -> None:
    sel = AppSelector(None, 0.3).select("kalkulator", APPS, llm=lambda s, n: "Calculator")
    assert (sel.app, sel.via, sel.p) == ("Calculator", "llm", None)


def test_a_failing_encoder_degrades_to_gemma() -> None:
    def broken(texts: list[str]) -> np.ndarray:
        raise RuntimeError("onnx exploded")

    sel = _selector(encode=broken).select("kalkulator", APPS, llm=lambda s, n: "Calculator")
    assert (sel.app, sel.via) == ("Calculator", "llm")


def test_an_uninstalled_app_is_never_a_class() -> None:
    s = _selector()
    s.warm(APPS)
    assert set(s._clf.classes_) == {*APPS, NONE}


def test_installing_an_app_refits() -> None:
    s = _selector()
    s.warm(APPS)
    s.warm([*APPS, "Chess"])
    assert "Chess" in set(s._clf.classes_)


def test_examples_merge_and_a_broken_user_file_is_skipped(tmp_path: Path) -> None:
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump({"apps": {"Notes": ["notatki"]}, "none": ["okno"]}))
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({"apps": {"Notes": ["notes app"], "Anki": ["fiszki"]}}))
    apps, none = load_examples((shipped, user, tmp_path / "missing.yaml"))
    assert apps == {"Notes": ["notatki", "notes app"], "Anki": ["fiszki"]}
    assert none == ["okno"]

    user.write_text("apps: [unclosed")
    apps, _ = load_examples((shipped, user))
    assert apps == {"Notes": ["notatki"]}


def test_shipped_examples_never_give_one_form_two_apps() -> None:
    """A form listed under two apps (or under an app and `none`) is a
    contradiction the head would quietly average away."""
    apps, none = load_examples((app_select.EXAMPLES_PATH,))
    owner: dict[str, str] = {}
    for name, forms in [*apps.items(), (NONE, none)]:
        for f in forms:
            key = f.lower()
            assert owner.setdefault(key, name) == name, f"{f!r}: {owner[key]} and {name}"


def test_resolve_embedder(tmp_path: Path, monkeypatch) -> None:
    assert resolve_embedder("") is None
    assert resolve_embedder(str(tmp_path)) is None
    (tmp_path / "onnx").mkdir()
    (tmp_path / "onnx" / "model.onnx").write_bytes(b"")
    assert resolve_embedder(str(tmp_path)) == tmp_path

    monkeypatch.setenv("HOME", str(tmp_path))
    snap = tmp_path / ".cache/huggingface/hub/models--BAAI--bge-m3/snapshots/abc"
    (snap / "onnx").mkdir(parents=True)
    (snap / "onnx" / "model.onnx").write_bytes(b"")
    assert resolve_embedder("BAAI/bge-m3") == snap
    assert resolve_embedder("BAAI/other") is None


# ── handle_open_app: when Spotlight may overrule a selector ──────────────

@pytest.fixture()
def opened(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    class _Done:
        returncode = 1  # `open -a <spoken>` fails: LaunchServices has no such name

    def fake_run(cmd, **kw):
        calls.append(cmd)
        done = _Done()
        if cmd[:2] != ["open", "-a"]:
            done.returncode = 0
        return done

    monkeypatch.setattr(cli_dispatch, "installed_apps", lambda: {"Claude": "/Applications/Claude.app"})
    monkeypatch.setattr(cli_dispatch.subprocess, "run", fake_run)
    monkeypatch.setattr(cli_dispatch, "_find_app_via_spotlight", lambda q: "/System/Applications/iPhone Mirroring.app")
    return calls


def test_an_explicit_none_is_not_overruled_by_spotlight(monkeypatch, opened) -> None:
    monkeypatch.setattr(cli_dispatch, "_select_app", lambda spoken, apps: (None, "embed p=0.71"))
    with pytest.raises(RuntimeError, match="no installed app matches"):
        cli_dispatch.handle_open_app({"app_name": "klon"})
    assert ["open", "/System/Applications/iPhone Mirroring.app"] not in opened


def test_spotlight_still_runs_when_no_selector_could_be_asked(monkeypatch, opened) -> None:
    def down(spoken, apps):
        raise ConnectionError("oMLX down")

    monkeypatch.setattr(cli_dispatch, "_select_app", down)
    assert "Spotlight match" in cli_dispatch.handle_open_app({"app_name": "klon"})


def test_a_selected_app_opens_by_path_and_says_how(monkeypatch, opened) -> None:
    monkeypatch.setattr(cli_dispatch, "_select_app", lambda spoken, apps: ("Claude", "embed p=0.88"))
    assert cli_dispatch.handle_open_app({"app_name": "klody"}) == (
        "Opened Claude (match for 'klody', embed p=0.88)"
    )
    assert opened == [["open", "/Applications/Claude.app"]]


def test_server_path_is_used_and_an_error_is_not_a_none(monkeypatch) -> None:
    monkeypatch.setattr(cli_dispatch, "get_server_url", lambda: "http://x")
    apps = {"Calculator": "/System/Applications/Calculator.app"}

    monkeypatch.setattr(cli_dispatch.client, "apps_select",
                        lambda url, s: {"app": "Calculator", "via": "embed", "p": 0.91})
    assert cli_dispatch._select_app("kalkulator", apps) == ("Calculator", "embed p=0.91")

    monkeypatch.setattr(cli_dispatch.client, "apps_select",
                        lambda url, s: {"app": None, "via": "error", "error": "oMLX down"})
    with pytest.raises(RuntimeError, match="oMLX down"):
        cli_dispatch._select_app("kalkulator", apps)


def test_unreachable_server_falls_back_to_local_gemma(monkeypatch) -> None:
    def unreachable(url, s):
        raise ConnectionError("refused")

    monkeypatch.setattr(cli_dispatch, "get_server_url", lambda: "http://x")
    monkeypatch.setattr(cli_dispatch.client, "apps_select", unreachable)
    monkeypatch.setattr(cli_dispatch, "select_app_llm", lambda s, names: "Calculator")
    apps = {"Calculator": "/System/Applications/Calculator.app"}
    assert cli_dispatch._select_app("kalkulator", apps) == ("Calculator", "llm")
