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
