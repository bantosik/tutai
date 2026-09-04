"""What `localai-workflow` owes a scheduler.

Both annotation passes are wired into `vmpipeline.sh` and fire on a
fifteen-minute timer, unattended. That turns two things which used to be
cosmetic into contracts:

- **Every line on stderr is a JSON object, and stdout is empty.** The
  pipeline's tagger wraps anything else as `level: error`, so a stray
  plain-text line becomes a permanent fault on /status.
- **A backend that is not answering is not a pipeline failure.** A
  non-zero exit sets the whole pass's exit code, which /status reads as
  the voice-memo pipeline being broken — while in fact the memos were
  fetched, transcribed and ingested, and only their annotation is late.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest

from localai.config import AppConfig
from localai.inbox import InboxStore
from localai import workflows


def _store(tmp_path: Path, n: int) -> InboxStore:
    store = InboxStore(tmp_path)
    for i in range(n):
        store.add(skill="ingest", transcript=f"memo {i}", snippet="",
                  response=f"memo {i}", source="memo")
    return store


def test_a_dead_backend_stops_the_pass_without_raising(tmp_path, monkeypatch, capsys):
    store = _store(tmp_path, 3)
    monkeypatch.setattr(workflows, "describable_vaults", lambda c: {"tango": "dance"})
    monkeypatch.setattr(workflows, "resolve_llm_backend",
                        lambda m: type("E", (), {"url": "http://127.0.0.1:1",
                                                 "api_key": ""})())

    def dead(*a, **kw):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(workflows, "_choice", dead)

    assert workflows.triage(AppConfig(), store, 10) == 0
    assert [i.get("vault") for i in store.items()] == [None, None, None]

    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [e["event"] for e in events] == ["backend_unreachable"]
    assert events[0]["level"] == "error"


def test_what_was_classified_before_the_failure_is_kept(tmp_path, monkeypatch):
    """Both passes write per item, so a broken pass loses no work and the
    remainder simply re-selects on the next fire."""
    store = _store(tmp_path, 3)
    monkeypatch.setattr(workflows, "describable_vaults", lambda c: {"tango": "dance"})
    monkeypatch.setattr(workflows, "resolve_llm_backend",
                        lambda m: type("E", (), {"url": "u", "api_key": ""})())

    calls = {"n": 0}

    def flaky(client, ep, model, system, user, options):
        calls["n"] += 1
        if calls["n"] > 2:          # first item classified, then the lights go out
            raise httpx.ReadTimeout("timed out")
        return "keep" if options == workflows.KEEP_LABELS else "tango"

    monkeypatch.setattr(workflows, "_choice", flaky)

    assert workflows.triage(AppConfig(), store, 10) == 1
    annotated = [i for i in store.items() if i.get("vault")]
    assert len(annotated) == 1
    assert annotated[0]["gate"] == "keep"
    assert annotated[0]["vault"] == "tango"


def test_the_registrys_inventory_is_dropped_and_its_warnings_are_not(capsys):
    """A pass over a quiet inbox must write nothing at all.

    The registry announces which skills it loaded every time it is built.
    In the menu app's log that is useful; repeated verbatim every fifteen
    minutes it is three quarters of a megabyte a year in a log whose
    whole design is that a clean pass writes nothing — while a parse
    error in a vault skill is exactly what someone needs to see.
    """
    workflows.quiet_reporter("info", "loaded 21 active skills")
    assert capsys.readouterr().err == ""

    workflows.quiet_reporter("warning", "parse error: bad frontmatter")
    entry = json.loads(capsys.readouterr().err)
    assert entry["level"] == "warning"
    assert entry["event"] == "skills"
    assert "parse error" in entry["detail"]


@pytest.mark.slow
def test_the_cli_speaks_only_json_and_exits_zero_when_the_backend_is_down(tmp_path):
    """End to end, as a stage would run it: real config, real store, a
    backend that is not there."""
    data = tmp_path / "data"
    data.mkdir()
    vault = tmp_path / "v" / ".localai"
    vault.mkdir(parents=True)
    (vault / "vault.md").write_text("---\ndescription: Notes about dancing.\n---\n")
    (tmp_path / "config.yaml").write_text(textwrap.dedent(f"""
        data_logging:
          enabled: true
          dir: {data}
        vaults:
        - name: v
          path: {tmp_path / "v"}
    """))
    _store(data, 1)          # one memo, so the pass reaches the network

    env = {**os.environ,
           "LOCALAI_CONFIG": str(tmp_path / "config.yaml"),
           "LOCALAI_LLM_URL": "http://127.0.0.1:1"}
    proc = subprocess.run([sys.executable, "-m", "localai.workflows", "triage"],
                          capture_output=True, text=True, env=env, timeout=120)

    assert proc.returncode == 0, "a sleeping backend is not a broken pipeline"
    assert proc.stdout == ""
    lines = [ln for ln in proc.stderr.splitlines() if ln.strip()]
    events = []
    for line in lines:
        entry = json.loads(line)      # anything else, a stage would tag as an error
        assert {"ts", "level", "event"} <= set(entry)
        events.append(entry["event"])
    assert "backend_unreachable" in events

    # And the memo is left un-annotated, so the next fire picks it up.
    assert InboxStore(data).items()[0].get("vault") is None
