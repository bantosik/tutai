"""Register-file semantics and opcode execution (docs/registers.md).

Executor side-effects are injected via ExecContext, so these tests run
with dict-backed fakes — no pbpaste/Quartz/LLM server needed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from localai.registers import (
    ExecContext,
    RegisterError,
    RegisterFile,
    execute,
    parse_console_command,
    preview,
)


@pytest.fixture()
def regs(tmp_path: Path) -> RegisterFile:
    return RegisterFile(path=tmp_path / "registers.json")


def make_ctx(
    clipboard: str = "",
    llm_reply: str = "LLM-RESULT",
    skills: dict[str, str] | None = None,
) -> tuple[ExecContext, dict]:
    """ExecContext with recording fakes. Returns (ctx, sink) where sink
    captures clipboard writes, pastes, and LLM prompts."""
    sink: dict = {"copied": [], "pasted": [], "prompts": []}

    def _llm(prompt: str) -> str:
        sink["prompts"].append(prompt)
        return llm_reply

    ctx = ExecContext(
        clipboard_read=lambda: clipboard,
        clipboard_write=lambda t: sink["copied"].append(t),
        paste=lambda t: sink["pasted"].append(t),
        llm=_llm,
        skill_body=lambda name: (skills or {}).get(name),
    )
    return ctx, sink


def run(text: str, regs: RegisterFile, ctx: ExecContext) -> str:
    op = parse_console_command(text)
    assert op is not None, f"{text!r} did not parse"
    return execute(op, regs, ctx)


# ── register file ─────────────────────────────────────────────────────────


def test_persistence_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "registers.json"
    a = RegisterFile(path=path)
    a.set_ring(2, "hello")
    a.set_named("tłumacz", "Translate: {1}")

    b = RegisterFile(path=path)
    assert b.get_ring(2) == "hello"
    assert b.get_named("tłumacz") == "Translate: {1}"


def test_corrupt_state_file_starts_empty(tmp_path: Path) -> None:
    path = tmp_path / "registers.json"
    path.write_text("{not json", encoding="utf-8")
    regs = RegisterFile(path=path)
    assert regs.snapshot() == [""] * 8


def test_free_index_is_lowest_empty(regs: RegisterFile) -> None:
    regs.set_ring(0, "a")
    regs.set_ring(2, "c")
    assert regs.free_index() == 1


def test_free_index_full_ring_raises(regs: RegisterFile) -> None:
    for i in range(8):
        regs.set_ring(i, f"v{i}")
    with pytest.raises(RegisterError):
        regs.free_index()


def test_on_change_fires_per_mutation(regs: RegisterFile) -> None:
    calls = []
    regs.on_change = lambda: calls.append(1)
    regs.set_ring(0, "x")
    regs.clear(0)
    regs.set_named("n", "v")
    assert len(calls) == 3


def test_cross_process_sync(tmp_path: Path) -> None:
    """Two RegisterFile instances on the same path model the menu app and
    the server sharing registers.json. Each must see the other's writes
    on next access (mtime-based reload), and a mutation must not clobber
    state written externally since our last load."""
    path = tmp_path / "registers.json"
    menubar = RegisterFile(path=path)
    server = RegisterFile(path=path)

    menubar.set_ring(0, "from voice")
    assert server.get_ring(0) == "from voice"     # server reloads on access

    server.set_ring(1, "from web console")        # syncs first, keeps r0
    assert menubar.get_ring(0) == "from voice"
    assert menubar.get_ring(1) == "from web console"

    server.set_named("saved", "prompt")
    assert menubar.get_named("saved") == "prompt"


# ── deterministic opcodes ─────────────────────────────────────────────────


def test_mov_clipboard(regs: RegisterFile) -> None:
    ctx, _ = make_ctx(clipboard="notatki ze spotkania")
    run("Rejestr 2 ze schowka", regs, ctx)
    assert regs.get_ring(2) == "notatki ze spotkania"


def test_mov_empty_clipboard_raises(regs: RegisterFile) -> None:
    ctx, _ = make_ctx(clipboard="  ")
    with pytest.raises(RegisterError):
        run("Rejestr 2 ze schowka", regs, ctx)


def test_mov_reg_to_reg_and_swap(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(1, "one")
    regs.set_ring(2, "two")
    run("Skopiuj rejestr 1 do rejestru 3", regs, ctx)
    assert regs.get_ring(3) == "one"
    run("Zamień rejestry 1 i 2", regs, ctx)
    assert regs.get_ring(1) == "two" and regs.get_ring(2) == "one"


def test_cat_into_free_register(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(0, "summary")
    regs.set_ring(1, "actions")
    run("Połącz rejestry 0 i 1", regs, ctx)
    assert regs.get_ring(2) == "summary\n\nactions"


def test_out_copy_and_paste(regs: RegisterFile) -> None:
    ctx, sink = make_ctx()
    regs.set_ring(4, "payload")
    run("Skopiuj rejestr 4", regs, ctx)
    assert sink["copied"] == ["payload"]
    run("Wklej rejestr 4", regs, ctx)
    assert sink["pasted"] == ["payload"]


def test_out_empty_register_raises(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    with pytest.raises(RegisterError):
        run("Wklej rejestr 4", regs, ctx)


def test_clr_one_and_all(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(0, "a")
    regs.set_ring(1, "b")
    run("Wyczyść rejestr 0", regs, ctx)
    assert regs.get_ring(0) == "" and regs.get_ring(1) == "b"
    run("Wyczyść rejestry", regs, ctx)
    assert regs.snapshot() == [""] * 8


def test_sto_and_named_mov(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(2, "Przetłumacz na formalny polski: {1}")
    run("Zapisz rejestr 2 jako tłumacz formalny", regs, ctx)
    assert regs.get_named("tłumacz-formalny") == "Przetłumacz na formalny polski: {1}"
    run("Wczytaj tłumacz formalny do rejestru 5", regs, ctx)
    assert regs.get_ring(5) == "Przetłumacz na formalny polski: {1}"


def test_show_lists_nonempty(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(1, "hello world")
    regs.set_named("saved", "x")
    out = run("Pokaż rejestry", regs, ctx)
    assert "r1: hello world" in out
    assert "@: saved" in out


# ── APL ───────────────────────────────────────────────────────────────────


def test_apl_positional_placeholder(regs: RegisterFile) -> None:
    ctx, sink = make_ctx(llm_reply="wynik")
    regs.set_ring(3, "Przetłumacz: {1}")
    regs.set_ring(1, "dzień dobry")
    run("Zastosuj rejestr 3 do rejestru 1", regs, ctx)
    assert sink["prompts"] == ["Przetłumacz: dzień dobry"]
    # Result lands in the lowest free register (r0).
    assert regs.get_ring(0) == "wynik"
    # %last updated for follow-up "zapisz wynik do rejestru N".
    assert ctx.last == "wynik"


def test_apl_no_placeholder_appends_args(regs: RegisterFile) -> None:
    ctx, sink = make_ctx()
    regs.set_ring(3, "Streszczenie w 3 punktach:")
    regs.set_ring(1, "długi tekst")
    run("Zastosuj rejestr 3 do rejestru 1", regs, ctx)
    assert sink["prompts"] == ["Streszczenie w 3 punktach:\n\ndługi tekst"]


def test_apl_skill_body_placeholders_map_to_arg(regs: RegisterFile) -> None:
    # Existing SKILL.md prompt bodies use {clipboard}/{transcript} — as
    # code registers they receive the first data operand instead.
    ctx, sink = make_ctx(skills={"translate": "Translate to English: {clipboard}"})
    regs.set_ring(1, "kot")
    run("Zastosuj translate do rejestru 1", regs, ctx)
    assert sink["prompts"] == ["Translate to English: kot"]


def test_apl_named_prefers_library_over_skill(regs: RegisterFile) -> None:
    ctx, sink = make_ctx(skills={"tłumacz": "SKILL BODY {1}"})
    regs.set_named("tłumacz", "LIBRARY {1}")
    regs.set_ring(1, "x")
    run("Zastosuj tłumacz do rejestru 1", regs, ctx)
    assert sink["prompts"] == ["LIBRARY x"]


def test_apl_unknown_name_raises(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(1, "x")
    with pytest.raises(RegisterError):
        run("Zastosuj nieistniejący do rejestru 1", regs, ctx)


def test_apl_in_place_overwrites_data_register(regs: RegisterFile) -> None:
    ctx, _ = make_ctx(llm_reply="poprawione")
    regs.set_ring(3, "Popraw gramatykę: {1}")
    regs.set_ring(1, "błendny tekst")
    run("Zastosuj rejestr 3 do rejestru 1 w miejscu", regs, ctx)
    assert regs.get_ring(1) == "poprawione"
    # r0 stays free — nothing allocated.
    assert regs.get_ring(0) == ""


def test_apl_on_clipboard(regs: RegisterFile) -> None:
    ctx, sink = make_ctx(clipboard="tekst ze schowka")
    regs.set_ring(3, "Streść: {1}")
    run("Zastosuj rejestr 3 do schowka", regs, ctx)
    assert sink["prompts"] == ["Streść: tekst ze schowka"]
    assert regs.get_ring(0) == "LLM-RESULT"


def test_apl_two_args(regs: RegisterFile) -> None:
    ctx, sink = make_ctx()
    regs.set_ring(3, "Porównaj {1} z {2}")
    regs.set_ring(1, "A")
    regs.set_ring(2, "B")
    run("Zastosuj rejestr 3 do rejestru 1 i 2", regs, ctx)
    assert sink["prompts"] == ["Porównaj A z B"]


def test_few_builds_deterministic_template(regs: RegisterFile) -> None:
    ctx, sink = make_ctx()
    regs.set_ring(1, "kot")
    regs.set_ring(2, "cat")
    regs.set_ring(3, "pies")
    regs.set_ring(4, "dog")
    run("FEW r1, r2, r3, r4", regs, ctx)
    template = regs.get_ring(0)  # lowest free
    assert "Wejście:\nkot" in template and "Wyjście:\ncat" in template
    assert "Wejście:\npies" in template and "Wyjście:\ndog" in template
    assert template.endswith("Wejście:\n{1}\n\nWyjście:")
    assert sink["prompts"] == []  # deterministic — no LLM call

    # The FEW output is immediately usable as APL code.
    regs.set_ring(5, "ryba")
    run("APL r0, r5", regs, ctx)
    assert sink["prompts"] and "Wejście:\nryba" in sink["prompts"][0]


def test_abs_induces_prompt_via_llm(regs: RegisterFile) -> None:
    ctx, sink = make_ctx(llm_reply="Przetłumacz na angielski: {1}")
    regs.set_ring(1, "kot")
    regs.set_ring(2, "cat")
    run("wyprowadź prompt z rejestrów 1 i 2", regs, ctx)
    assert len(sink["prompts"]) == 1
    assert "Wejście:\nkot" in sink["prompts"][0]
    assert "Wyjście:\ncat" in sink["prompts"][0]
    assert regs.get_ring(0) == "Przetłumacz na angielski: {1}"
    assert ctx.last == "Przetłumacz na angielski: {1}"


def test_abs_appends_placeholder_when_model_drops_it(regs: RegisterFile) -> None:
    ctx, _ = make_ctx(llm_reply="Przetłumacz na angielski.")
    regs.set_ring(1, "kot")
    regs.set_ring(2, "cat")
    run("ABS r1, r2", regs, ctx)
    assert regs.get_ring(0).endswith("{1}")


def test_abs_echo_guard_rejects_regurgitated_example(regs: RegisterFile) -> None:
    """Regression: the model returned the example OUTPUT with a {1}
    jammed in front instead of an induced instruction ("- {1} - Szukaj
    **terminu specyficznie określonego** — …"). ABS must refuse and NOT
    write the garbage into a register."""
    example_out = (
        "- Szukaj **terminu specyficznie określonego** — z literatury, "
        "psychologii, ekonomii, filozofii, statystyki, inżynierii."
    )
    ctx, _ = make_ctx(llm_reply="- {1} " + example_out)
    regs.set_ring(1, "- Look for a **set term** — from literature, psychology.")
    regs.set_ring(2, example_out)
    with pytest.raises(RegisterError, match="powtórzył przykład"):
        run("ABS r1, r2", regs, ctx)
    assert regs.get_ring(0) == ""  # nothing written

    # Echoing the INPUT example is just as wrong.
    ctx2, _ = make_ctx(
        llm_reply="- Look for a **set term** — from literature, psychology. {1}"
    )
    with pytest.raises(RegisterError, match="powtórzył przykład"):
        run("ABS r1, r2", regs, ctx2)

    # A legit instruction that merely mentions a few example words passes.
    ctx3, _ = make_ctx(
        llm_reply="Przetłumacz poniższą listę punktów z angielskiego na polski: {1}"
    )
    run("ABS r1, r2", regs, ctx3)
    assert regs.get_ring(0).startswith("Przetłumacz")


def test_abs_meta_prompt_carries_the_contract(regs: RegisterFile) -> None:
    """The induction prompt must spell out the anti-echo rule, the {1}
    contract, and contain the worked example — that's what keeps local
    models from regurgitating."""
    ctx, sink = make_ctx(llm_reply="Zrób coś z: {1}")
    regs.set_ring(1, "we")
    regs.set_ring(2, "wy")
    run("ABS r1, r2", regs, ctx)
    prompt = sink["prompts"][0]
    assert "NIE przepisuj treści przykładów" in prompt
    assert "placeholder {1}" in prompt
    assert "Wzór działania" in prompt
    assert prompt.rstrip().endswith("Wyjście:\nwy")


def test_few_empty_register_raises(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    regs.set_ring(1, "kot")
    with pytest.raises(RegisterError):
        run("FEW r1, r2", regs, ctx)  # r2 empty


def test_set_console_op(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    run("SET r2 ręcznie wpisany tekst", regs, ctx)
    assert regs.get_ring(2) == "ręcznie wpisany tekst"


def test_set_named_name_is_single_token(regs: RegisterFile) -> None:
    # SET @name takes ONE token as the name (unlike STO's "jako …" tail);
    # everything after the first whitespace is the text. The web editor
    # always sends pre-normalized single-token names.
    ctx, _ = make_ctx()
    run("SET @Mój Styl nowy prompt: {1}", regs, ctx)
    assert regs.get_named("mój") == "Styl nowy prompt: {1}"


def test_set_and_clr_named(regs: RegisterFile) -> None:
    ctx, _ = make_ctx()
    run("SET @moj-styl Przepisz w moim stylu: {1}", regs, ctx)
    assert regs.get_named("moj-styl") == "Przepisz w moim stylu: {1}"

    # Overwrite in place (the Edit→Save path).
    run("SET @moj-styl Wersja 2: {1}", regs, ctx)
    assert regs.get_named("moj-styl") == "Wersja 2: {1}"

    # Editing a skill name creates a shadowing copy — resolution prefers it.
    ctx2, sink = make_ctx(skills={"translate": "SKILL {1}"})
    run("SET @translate MOJA WERSJA {1}", regs, ctx2)
    regs.set_ring(1, "x")
    run("zastosuj translate do rejestru 1", regs, ctx2)
    assert sink["prompts"] == ["MOJA WERSJA x"]

    # Delete removes the saved entry; the skill resurfaces via fallback.
    run("CLR @translate", regs, ctx2)
    assert regs.get_named("translate") is None
    run("zastosuj translate do rejestru 1", regs, ctx2)
    assert sink["prompts"][-1] == "SKILL x"

    # Deleting something that isn't saved is a user error, not a no-op.
    with pytest.raises(RegisterError):
        run("CLR @translate", regs, ctx2)


def test_asm_apl_in_place(regs: RegisterFile) -> None:
    ctx, _ = make_ctx(llm_reply="lepiej")
    regs.set_ring(3, "Popraw: {1}")
    regs.set_ring(1, "gorzej")
    run("APL! r3, r1", regs, ctx)
    assert regs.get_ring(1) == "lepiej"


# ── misc ──────────────────────────────────────────────────────────────────


def test_preview_flattens_and_truncates() -> None:
    assert preview("a\nb\tc") == "a b c"
    long = "x" * 100
    assert len(preview(long)) == 40
    assert preview(long).endswith("…")
