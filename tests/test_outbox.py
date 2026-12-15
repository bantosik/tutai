"""Outboxes: a file leaves, and nobody here knows who picks it up.

Hence the three things pinned below — never overwrite, never leave a
partial file, never invent the folder — plus that a bad label is caught
before a model call is spent on it, on every path that can deliver.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from localai import outbox, pipeline as pipeline_module, server, workflows
from localai.config import AppConfig, OutboxConfig, load_config
from localai.doctor import FAIL, OK, check_outboxes
from localai.inbox import InboxStore
from localai.outbox import OutboxError, deliver, filename_for, resolve
from localai.skills import Skill, required_permissions
from localai.wake_listener import CaptureProfile


@pytest.fixture()
def box(tmp_path: Path) -> OutboxConfig:
    (tmp_path / "print").mkdir()
    return OutboxConfig(label="print", path=str(tmp_path / "print"))


def files(box: OutboxConfig) -> list[str]:
    """Everything in the folder, hidden leftovers included."""
    return sorted(p.name for p in box.resolved_path.iterdir())


# ── config and resolution ────────────────────────────────────────────────

def test_outboxes_load_from_yaml(monkeypatch, tmp_path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"outboxes": [{"label": "print", "path": "~/x"}]}))
    monkeypatch.setenv("LOCALAI_CONFIG", str(p))
    [loaded] = load_config().outboxes
    assert loaded.label == "print"
    assert loaded.resolved_path == Path.home() / "x"


def test_an_unknown_label_names_the_ones_that_exist(box) -> None:
    with pytest.raises(OutboxError, match="'prnt'.*print"):
        resolve([box], {"output": "outbox", "outbox": "prnt"})


def test_a_missing_folder_is_refused_not_created(tmp_path) -> None:
    gone = OutboxConfig(label="usb", path=str(tmp_path / "unmounted"))
    with pytest.raises(OutboxError, match="not found"):
        resolve([gone], {"outbox": "usb"})
    assert not (tmp_path / "unmounted").exists()


# ── delivery ─────────────────────────────────────────────────────────────

def test_a_taken_name_gets_a_suffix_and_nothing_is_overwritten(box) -> None:
    for text in ("one", "two", "three"):
        deliver(box, "a.md", text)
    assert files(box) == ["a-2.md", "a-3.md", "a.md"]
    assert (box.resolved_path / "a.md").read_text() == "one\n"


def test_it_still_never_overwrites_without_hard_links(box, monkeypatch) -> None:
    def no_links(*_a):
        raise OSError("not supported")

    monkeypatch.setattr(outbox.os, "link", no_links)
    deliver(box, "a.md", "one")
    deliver(box, "a.md", "two")
    assert files(box) == ["a-2.md", "a.md"]
    assert (box.resolved_path / "a.md").read_text() == "one\n"


@pytest.mark.parametrize("empty", ["", "  \n", "[]", "{}"])
def test_an_empty_result_is_not_a_file(box, empty) -> None:
    with pytest.raises(OutboxError, match="empty"):
        deliver(box, "a.md", empty)
    assert files(box) == []


# ── pdf ──────────────────────────────────────────────────────────────────

def _pdf_text(path: Path) -> list[str]:
    """Text per page, read back by macOS's own PDF reader."""
    import Quartz
    from Foundation import NSURL  # pyright: ignore[reportAttributeAccessIssue]

    quartz: Any = Quartz
    doc = quartz.PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(path)))
    return [doc.pageAtIndex_(n).string() for n in range(doc.pageCount())]


@pytest.mark.macos
def test_a_pdf_name_renders_markdown_off_the_main_thread(box) -> None:
    # A workflow runs on a worker thread, which is what rules out AppKit's
    # HTML route.
    with ThreadPoolExecutor(1) as pool:
        path = pool.submit(deliver, box, "a.pdf", "# Żółć\n\n- **jaźń**\n").result()
    assert path.read_bytes().startswith(b"%PDF")
    [page] = _pdf_text(path)
    assert "Żółć" in page and "jaźń" in page
    assert "#" not in page and "**" not in page


@pytest.mark.macos
def test_a_long_pdf_keeps_its_last_line(box) -> None:
    body = "\n\n".join(f"Akapit {n}. " + "słowo " * 60 for n in range(60))
    pages = _pdf_text(deliver(box, "a.pdf", body + "\n\nOSTATNI"))
    assert len(pages) > 1
    assert "OSTATNI" in pages[-1]


def test_a_pdf_that_cannot_be_made_leaves_nothing(box, monkeypatch) -> None:
    from localai import pdf

    def broken(_text):
        raise RuntimeError("boom")

    monkeypatch.setattr(pdf, "render_pdf", broken)
    with pytest.raises(OutboxError, match="boom"):
        deliver(box, "a.pdf", "x")
    assert files(box) == []


# ── filenames ────────────────────────────────────────────────────────────

def test_the_name_comes_from_the_title_or_the_skill() -> None:
    spec = {"filename": "{date}-{slug}.txt"}
    assert filename_for(spec, "# Żółta łódź\n", fallback="s", date="2026-01-02") == (
        "2026-01-02-zolta-lodz.txt")
    assert filename_for(spec, "no heading", fallback="translate", date="2026-01-02") == (
        "2026-01-02-translate.txt")


def test_the_default_name_is_timestamped() -> None:
    assert re.fullmatch(r"\d{14}-s\.md", filename_for({}, "x", fallback="s"))


@pytest.mark.parametrize("bad", ["../{slug}.md", "sub/{slug}.md", ".{slug}"])
def test_a_name_cannot_leave_the_folder_or_hide(bad) -> None:
    with pytest.raises(OutboxError, match="bad outbox filename"):
        filename_for({"filename": bad}, "x", fallback="s")


# ── permissions, doctor ──────────────────────────────────────────────────

def test_the_permission_is_required_for_scripts_too() -> None:
    assert "outbox.write" in required_permissions({"kind": "llm", "output": "outbox"})
    assert "outbox.write" in required_permissions({"kind": "python", "outbox": "print"})
    # And "outbox" must not be mistaken for the inbox sink.
    assert "inbox.write" not in required_permissions({"kind": "llm", "output": "outbox"})


def test_doctor_reports_missing_folders_and_duplicate_labels(box) -> None:
    assert check_outboxes([]).status == OK
    assert check_outboxes([box]).status == OK
    bad = check_outboxes([box, box, OutboxConfig(label="usb", path="/nope/nope")])
    assert bad.status == FAIL
    assert "duplicate" in bad.detail and "usb" in bad.detail


# ── voice path ───────────────────────────────────────────────────────────

@pytest.fixture()
def voice(box, monkeypatch):
    """A Pipeline with only what the skill handlers touch, plus a record
    of LLM calls, clipboard writes and notifications."""
    from localai import cli_dispatch

    p = pipeline_module.Pipeline.__new__(pipeline_module.Pipeline)
    p.config = AppConfig(outboxes=[box])
    p.server_url = "http://test"
    seen: dict = {"llm": 0, "copied": [], "notes": []}

    def llm(*_a, **_k):
        seen["llm"] += 1
        return "# Tytuł\n\ntreść"

    monkeypatch.setattr(pipeline_module.client, "llm", llm)
    monkeypatch.setattr(pipeline_module, "_pbcopy", seen["copied"].append)
    monkeypatch.setattr(cli_dispatch, "_notify", lambda t, m="": seen["notes"].append((t, m)))
    return p, seen


def _speak(p, **dispatch):
    return p._handle_llm_skill(
        skill_name="s", dispatch_spec={"kind": "llm", "output": "outbox", **dispatch},
        backend=None, prompt_template="x", transcript_body="")


def test_a_spoken_skill_delivers_and_says_where(voice, box) -> None:
    p, seen = voice
    _speak(p, outbox="print", filename="{slug}.md")
    assert files(box) == ["tytul.md"]
    assert seen["notes"] == [("LocalAI: s → outbox", "print: tytul.md")]


def test_a_bad_label_costs_no_model_call(voice) -> None:
    p, seen = voice
    with pytest.raises(OutboxError):
        _speak(p, outbox="nope")
    assert seen["llm"] == 0


def test_a_failed_delivery_keeps_the_answer_on_the_clipboard(voice) -> None:
    p, seen = voice
    with pytest.raises(OutboxError, match="w schowku"):
        _speak(p, outbox="print", filename="a/b.md")
    assert seen["copied"] == ["# Tytuł\n\ntreść"]


@pytest.mark.slow
def test_a_script_can_write_files_itself_or_hand_over_stdout(voice, box, tmp_path) -> None:
    p, _ = voice
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "run.py").write_text(
        "import os, pathlib\n"
        "pathlib.Path(os.environ['LOCALAI_OUTBOX'], 'own.bin').write_bytes(b'\\x00')\n"
        "print('from stdout')\n")

    def run(**dispatch):
        return p._handle_subprocess_skill(
            kind="python", skill_name="s", bundle_dir=tmp_path, sandbox={"timeout_s": 30},
            requires={}, transcript_body="",
            dispatch_spec={"script": "run.py", "outbox": "print", **dispatch})

    run()
    assert files(box) == ["own.bin"]
    run(output="outbox", filename="out.txt")
    assert files(box) == ["out.txt", "own.bin"]
    assert (box.resolved_path / "out.txt").read_text() == "from stdout\n"


# ── HTTP path (/skills/run) ──────────────────────────────────────────────

def _skill(**dispatch) -> Skill:
    return Skill(name="w", description="d", triggers=[],
                 capture=CaptureProfile(silence_s=1.0, max_s=1.0),
                 dispatch={"kind": "llm", "output": "outbox", **dispatch},
                 permissions=[], body="PROMPT {memos}", source_path=Path("x"))


def test_the_http_path_delivers_and_refuses_a_bad_label(box, monkeypatch) -> None:
    skill = _skill(outbox="print", filename="{slug}.md")

    class Models:
        config = AppConfig(outboxes=[box])
        skills = {"w": skill}

    async def llm(_req):
        return {"text": "hello"}

    monkeypatch.setattr(server, "_models", Models())
    monkeypatch.setattr(server, "llm", llm)
    monkeypatch.setattr(server, "_srv_notify", lambda *a: None)
    client = TestClient(server.app)

    r = client.post("/skills/run", json={"name": "w"})
    assert r.status_code == 200 and r.json()["note"] == "print: w.md"
    assert files(box) == ["w.md"]

    skill.dispatch["outbox"] = "nope"
    assert client.post("/skills/run", json={"name": "w"}).status_code == 409


# ── workflows ────────────────────────────────────────────────────────────

def _run(monkeypatch, tmp_path, box, skill, **kw):
    """Run over one real library item; returns (written, item after)."""
    store = InboxStore(tmp_path / "data")
    item = store.add(skill="voice-memo", snippet="", transcript="", response="memo",
                     source="memo", lane="library",
                     meta={"source": "20231013 182148-A.m4a"})
    monkeypatch.setattr(workflows, "selectable", lambda items, *a: items)
    monkeypatch.setattr(workflows, "_llm", lambda *a: "# Plan\n\nbody")
    n = workflows.run_workflow(AppConfig(outboxes=[box]), store, None, skill,
                               limit=9, **{"dry_run": False, **kw})
    return n, next(i for i in store.items() if i["id"] == item["id"])


def test_a_global_workflow_delivers_and_records_where(monkeypatch, tmp_path, box) -> None:
    skill = _skill(workflow=True, group="item", outbox="print", filename="{date}-{slug}.md")
    n, item = _run(monkeypatch, tmp_path, box, skill)
    assert n == 1
    # The recording's date, not today's.
    assert files(box) == ["2023-10-13-plan.md"]
    assert item["stages"]["w"]["output"] == "outbox:print/2023-10-13-plan.md"
    assert item["lane"] == "library"


def test_a_dry_run_delivers_nothing(monkeypatch, tmp_path, box) -> None:
    skill = _skill(workflow=True, group="item", outbox="print")
    _run(monkeypatch, tmp_path, box, skill, dry_run=True)
    assert files(box) == []


@pytest.mark.parametrize("dispatch", [
    {"outbox": "nope"},
    {"outbox": "print", "output": "inbox+outbox"},
])
def test_a_misdeclared_workflow_raises_before_generating(
    monkeypatch, tmp_path, box, dispatch,
) -> None:
    # Raised, not returned as 0: the run registry shows 0 as "nothing to
    # do", and a broken setup must show as failed.
    with pytest.raises(OutboxError):
        _run(monkeypatch, tmp_path, box, _skill(workflow=True, **dispatch))


def test_a_truncated_result_is_failed_not_delivered(monkeypatch, tmp_path, box) -> None:
    store = InboxStore(tmp_path / "data")
    store.add(skill="m", snippet="", transcript="", response="memo", source="memo",
              lane="library", meta={"source": "20231013 182148-A.m4a"})

    def cut(*_a):
        raise workflows.TruncatedError("cut off")

    monkeypatch.setattr(workflows, "selectable", lambda items, *a: items)
    monkeypatch.setattr(workflows, "_llm", cut)
    n = workflows.run_workflow(AppConfig(outboxes=[box]), store, None,
                               _skill(workflow=True, group="item", outbox="print"),
                               dry_run=False, limit=9)
    assert n == 0 and files(box) == []
    assert store.items()[0]["stages"]["w"]["status"] == "failed"


def test_an_inbox_only_workflow_is_not_offered_to_the_voice_classifier(monkeypatch) -> None:
    spoken = _skill(workflow=True)
    spoken.name, spoken.triggers = "spoken", ["print it"]
    silent = _skill(workflow=True)
    silent.name = "silent"

    class Registry(dict):
        def names(self):
            return list(self)

    class Models:
        config = AppConfig()
        skills = Registry(spoken=spoken, silent=silent)

    Models.config.models.llm_intent_fast_model = "m"
    offered: list = []

    async def choose(**kw):
        offered.extend(kw["constraint"]["choice"])
        return "none"

    monkeypatch.setattr(server, "_models", Models())
    monkeypatch.setattr(server, "resolve_llm_backend",
                        lambda _c: SimpleNamespace(url="http://t", api_key=""))
    monkeypatch.setattr(server, "_oml_constrained", choose)
    TestClient(server.app).post("/skills/classify", json={"text": "do druku"})
    assert offered == ["spoken", "none"]
