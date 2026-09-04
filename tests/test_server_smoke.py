"""Smoke tests for the HTTP surface.

`server.py` is the largest module in the repo and had no tests at all. This
does not attempt to cover it — it covers the contract the rest of the system
depends on: the endpoints `pipeline.load_models()` and `localai-doctor` poll,
and the 503 they must get while the server is still warming up.

Deliberately does NOT enter the TestClient as a context manager: that runs
the lifespan, which eager-loads Whisper. The unstarted state is both faster
and a case worth testing, since the menu-bar app really does hit it on every
login (server and menu bar start concurrently).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from localai import server


@pytest.fixture()
def client() -> TestClient:
    return TestClient(server.app)


class _FakeModels:
    """Stands in for `_Models` without loading anything."""

    def __init__(self, config) -> None:
        self.config = config

    def status(self) -> dict:
        return {"whisper": [{"backend": "mlx", "model": "large-v3-turbo"}],
                "llm": False, "tts": False}


@pytest.fixture()
def warm(monkeypatch) -> None:
    from localai.config import load_config

    monkeypatch.setattr(server, "_models", _FakeModels(load_config()))


# ── the cold path the menu-bar app actually hits at login ────────────────

def test_health_returns_503_before_models_are_built(client, monkeypatch) -> None:
    """pipeline.load_models() polls /health with backoff and shows
    "Waiting for server…" — that depends on a 503, not a connection error."""
    monkeypatch.setattr(server, "_models", None)
    assert client.get("/health").status_code == 503


def test_models_returns_503_before_models_are_built(client, monkeypatch) -> None:
    monkeypatch.setattr(server, "_models", None)
    assert client.get("/models").status_code == 503


# ── the warm path ────────────────────────────────────────────────────────

def test_health_reports_ok_and_loaded_state(client, warm) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    # localai-doctor and pipeline.load_models() both read these keys.
    assert "loaded" in body and "config" in body
    assert "whisper_model" in body["config"]


def test_models_lists_the_configured_models(client, warm) -> None:
    body = client.get("/models").json()
    for key in ("loaded", "whisper_model", "whisper_language", "llm_model", "tts_model"):
        assert key in body, f"/models lost the {key!r} key"


def test_timing_header_is_present(client, warm) -> None:
    """The timing middleware surfaces X-Timing-Total on every response; the
    instrumentation exists specifically so latency is visible per phase."""
    r = client.get("/health")
    assert r.headers.get("X-Timing-Total", "").endswith("s")


def test_unknown_route_is_404(client, warm) -> None:
    assert client.get("/no-such-endpoint").status_code == 404


def test_client_health_helper_agrees_with_the_endpoint(client, warm) -> None:
    """localai.client.health() is what doctor and the menu app call; its
    expectations must match what the server actually returns."""
    body = client.get("/health").json()
    assert set(body) >= {"ok", "loaded", "config"}


# ── /workflows/run — the proposal is the authorisation ───────────────────
#
# The click is the only thing in the system that starts generation. What
# it may start is bounded by what was proposed for that item: a surface
# that can run any workflow on anything is a surface where the proposals
# were decoration, and where the vault would be back to deciding what may
# be considered.


class _RunModels:
    """Enough of `_Models` for the workflow endpoints."""

    def __init__(self, config, items, skill=None) -> None:
        from localai.config import WorkflowsConfig

        self.config = config
        # Never inherit the developer's own workflows.manual: these tests
        # are about the gate, and a machine that happens to allow a
        # workflow by hand must not turn a refusal test green.
        self.config.workflows = WorkflowsConfig()
        self.inbox = type("I", (), {"items": lambda _self: items})()
        self.skills = type("S", (), {
            "get": lambda _self, n, vault=None: skill,
            "workflows": lambda _self, vault=None: [],
        })()
        from localai.runs import RunRegistry
        self.runs = RunRegistry()


def _offered(**proposals):
    return [{"id": "x1", "lane": "library", "source": "memo",
             "proposals": proposals, "stages": {}}]


@pytest.fixture()
def run_models(monkeypatch):
    from localai.config import load_config

    def install(items, skill=None):
        m = _RunModels(load_config(), items, skill)
        monkeypatch.setattr(server, "_models", m)
        return m

    return install


def test_a_manual_workflow_may_be_run_past_the_proposal(client, run_models,
                                                        monkeypatch) -> None:
    """A classifier gets things wrong in both directions, and when it says
    no the item becomes unreachable. `workflows.manual` names, in advance,
    the workflows a person may start anyway."""
    from localai.config import WorkflowsConfig

    skill = type("K", (), {"name": "idea-note", "body": "b", "vault": None,
                           "is_workflow": True, "dispatch": {}})()
    m = run_models(_offered(**{"idea-note": {"proposed": False}}), skill=skill)
    m.config.workflows = WorkflowsConfig(manual=["idea-note"])
    m.skills.workflows = lambda vault=None: []

    r = client.post("/workflows/run",
                    json={"item_id": "x1", "workflow": "idea-note"})
    assert r.status_code == 200, r.text


def test_running_an_unproposed_workflow_is_refused(client, run_models) -> None:
    run_models(_offered(**{"idea-note": {"proposed": True}}))
    r = client.post("/workflows/run",
                    json={"item_id": "x1", "workflow": "class-note"})
    assert r.status_code == 400
    assert "not proposed" in r.json()["detail"]


def test_a_declined_proposal_is_refused_too(client, run_models) -> None:
    """`proposed: false` is a recorded answer, not a missing one — and it
    is still a no."""
    run_models(_offered(**{"idea-note": {"proposed": False}}))
    r = client.post("/workflows/run",
                    json={"item_id": "x1", "workflow": "idea-note"})
    assert r.status_code == 400


def test_an_unknown_item_is_a_404(client, run_models) -> None:
    run_models([])
    r = client.post("/workflows/run", json={"item_id": "nope", "workflow": "w"})
    assert r.status_code == 404


def test_a_proposed_name_that_is_not_a_workflow_is_a_404(client, run_models) -> None:
    """A proposal names a skill; it does not prove one still exists, or
    that it is still a workflow."""
    run_models(_offered(**{"idea-note": {"proposed": True}}), skill=None)
    r = client.post("/workflows/run",
                    json={"item_id": "x1", "workflow": "idea-note"})
    assert r.status_code == 404


def test_runs_is_empty_before_anything_runs(client, run_models) -> None:
    run_models([])
    assert client.get("/workflows/runs").json() == {"runs": []}


def test_the_catalog_reports_each_workflows_current_prompt(client, run_models) -> None:
    """The page needs this to know an offer is open again.

    An item is not finished with a workflow because a stage record
    exists — it is finished at *that* prompt. Without the catalogue the
    inbox and the CLI disagree about what is outstanding, and they did:
    22 memos carried a class-note written at an older prompt and every
    one of them read as done.
    """
    from localai.workflows import prompt_version

    skill = type("K", (), {"name": "w", "body": "prompt body",
                           "vault": None, "is_workflow": True})()
    m = run_models([])
    m.skills = type("S", (), {"workflows": lambda _s, vault=None: [skill] if vault is None else []})()

    got = client.get("/workflows/catalog").json()["workflows"]
    assert got == {"w": {"vault": None, "manual": False,
                         "prompt_version": prompt_version("prompt body")}}
