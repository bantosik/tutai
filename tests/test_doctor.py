"""Health checks must be right about health.

A doctor that cries wolf is worse than no doctor: the first version of
`check_no_crash_loop` reported both healthy agents as crash-looping (the logs
are never rotated, so a months-old failure sits in the tail forever), and a
`codesign -v` check would have failed permanently on a correctly-signed
bundle. Both false positives are pinned here.
"""

from __future__ import annotations

from pathlib import Path

from localai.doctor import (
    FAIL,
    OK,
    WARN,
    check_agent,
    check_bundle_identity,
    check_bundle_linkage,
    check_bundle_tracks_homebrew,
    check_log_sizes,
    check_no_crash_loop,
    check_omlx_models,
    check_omlx_server,
)

OTOOL_OK = """/path/to/LocalAI:
\t/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation (compatibility version 150.0.0)
\t/opt/homebrew/Cellar/python@3.13/3.13.15/Frameworks/Python.framework/Versions/3.13/Python (compatibility version 3.13.0)
\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)
"""


# ── linkage ──────────────────────────────────────────────────────────────

def test_linkage_ok_when_every_library_resolves() -> None:
    r = check_bundle_linkage(OTOOL_OK, exists=lambda p: True)
    assert r.status == OK


def test_linkage_fails_when_a_library_is_gone() -> None:
    """The actual crash-loop incident: Homebrew moved 3.13.2 → 3.13.15 and
    deleted the old Cellar directory while the bundle still linked it."""
    r = check_bundle_linkage(OTOOL_OK, exists=lambda p: False)
    assert r.status == FAIL
    assert "install.sh" in r.fix


def test_linkage_only_checks_homebrew_paths() -> None:
    """System frameworks are not our problem and must not be probed."""
    probed: list[str] = []

    def _exists(p: str) -> bool:
        probed.append(p)
        return True

    check_bundle_linkage(OTOOL_OK, exists=_exists)
    assert probed and all(p.startswith("/opt/homebrew/") for p in probed)


# ── freshness (the early warning) ────────────────────────────────────────

def test_freshness_ok_when_bundle_matches_current_homebrew() -> None:
    r = check_bundle_tracks_homebrew(
        OTOOL_OK, "/opt/homebrew/Cellar/python@3.13/3.13.15"
    )
    assert r.status == OK


def test_freshness_fails_while_the_old_cellar_dir_still_exists() -> None:
    """This is the window the linkage check cannot see: both versions are on
    disk, everything still resolves, but the next `brew cleanup` turns it
    into a crash loop. Catching it here is the whole point."""
    r = check_bundle_tracks_homebrew(
        OTOOL_OK, "/opt/homebrew/Cellar/python@3.13/3.13.20"
    )
    assert r.status == FAIL
    assert "3.13.15" in r.detail and "3.13.20" in r.detail


def test_freshness_warns_rather_than_fails_when_opt_is_unresolvable() -> None:
    r = check_bundle_tracks_homebrew(OTOOL_OK, None)
    assert r.status == WARN


# ── identity ─────────────────────────────────────────────────────────────

def test_identity_ok_for_the_scoped_bundle() -> None:
    out = "Executable=/x/LocalAI\nIdentifier=com.localai.agent\nFormat=Mach-O thin\n"
    assert check_bundle_identity(out).status == OK


def test_identity_fails_if_it_reverts_to_stock_python() -> None:
    """TCC grants are keyed to the identifier — losing it silently moves the
    Microphone grant onto the global interpreter."""
    out = "Executable=/x/LocalAI\nIdentifier=org.python.python\n"
    r = check_bundle_identity(out)
    assert r.status == FAIL
    assert "com.localai.agent" in r.detail


def test_identity_fails_when_unsigned() -> None:
    assert check_bundle_identity("code object is not signed at all").status == FAIL


# ── agents ───────────────────────────────────────────────────────────────

def test_agent_running() -> None:
    out = "com.localai.server = {\n\tstate = running\n\tpid = 1234\n}"
    r = check_agent("com.localai.server", out)
    assert r.status == OK and "1234" in r.detail


def test_agent_not_loaded() -> None:
    r = check_agent("com.localai.server", None)
    assert r.status == FAIL and "not loaded" in r.detail


def test_agent_loaded_but_not_running() -> None:
    out = "com.localai.menubar = {\n\tstate = waiting\n}"
    r = check_agent("com.localai.menubar", out)
    assert r.status == FAIL


# ── crash loop (the false positive that shipped first) ───────────────────

def test_crash_loop_detected_when_nothing_started_after_the_failure() -> None:
    log = (
        "dyld[760]: Library not loaded: /opt/homebrew/Cellar/python@3.13/3.13.2/...\n"
        "  Reason: tried: '...' (no such file)\n"
    )
    r = check_no_crash_loop("com.localai.menubar", log)
    assert r.status == FAIL


def test_historical_loader_failures_are_not_a_current_crash_loop() -> None:
    """These logs are never rotated. A failure from weeks ago stays in the
    tail forever; if a startup marker appears after it, the agent is fine.
    The first version of this check failed here and reported two healthy,
    running agents as crash-looping."""
    log = (
        "dyld[760]: Library not loaded: /opt/homebrew/.../Python\n"
        "  Reason: tried: '...' (no such file)\n"
        "[skills] loaded 20 active skills (137 triggers): ask, dictation\n"
        "[icon] state=listening symbol=waveform\n"
    )
    r = check_no_crash_loop("com.localai.menubar", log)
    assert r.status == OK


def test_clean_log_is_ok() -> None:
    r = check_no_crash_loop("com.localai.server", "[timing] http GET /health 0.001s\n")
    assert r.status == OK


# ── log sizes ────────────────────────────────────────────────────────────

def test_log_sizes_ok_under_the_ceiling() -> None:
    assert check_log_sizes({Path("/tmp/a.log"): 1024}, limit_mb=25).status == OK


def test_log_sizes_warn_over_the_ceiling() -> None:
    r = check_log_sizes({Path("/tmp/localai-app.log"): 40 * 1024 * 1024}, limit_mb=25)
    assert r.status == WARN
    assert "logscan" in r.fix


def test_log_sizes_ok_when_no_logs_exist_yet() -> None:
    assert check_log_sizes({}).status == OK


# ── oMLX: verified, never provisioned, and probed without credentials ────

def test_omlx_401_counts_as_reachable() -> None:
    """The liveness probe sends no Authorization header on purpose. oMLX
    answers 401 when it is up and enforcing auth, so a refusal IS the
    positive signal — which is why this check never touches the API key."""
    r = check_omlx_server(401)
    assert r.status == OK
    assert "reachable" in r.detail


def test_omlx_403_also_counts_as_reachable() -> None:
    assert check_omlx_server(403).status == OK


def test_omlx_200_is_reachable_with_auth_disabled() -> None:
    r = check_omlx_server(200)
    assert r.status == OK and "auth disabled" in r.detail


def test_omlx_unreachable_fails_with_a_real_command() -> None:
    r = check_omlx_server(None)
    assert r.status == FAIL
    # oMLX has no `pull`; `start` and `diagnose` are real subcommands.
    assert "omlx start" in r.fix
    assert "omlx pull" not in r.fix


def test_omlx_unexpected_status_warns_rather_than_fails() -> None:
    assert check_omlx_server(500).status == WARN


def test_omlx_models_present() -> None:
    required = {"llm_remote_model": "Qwen2.5-32B-Instruct-4bit"}
    r = check_omlx_models(required, {"Qwen2.5-32B-Instruct-4bit", "other"})
    assert r.status == OK


def test_omlx_models_missing_names_the_config_key_and_a_real_remedy() -> None:
    required = {
        "llm_remote_model": "Qwen2.5-32B-Instruct-4bit",
        "llm_intent_fast_model": "gemma-4-e4b-it-4bit",
    }
    r = check_omlx_models(required, {"Qwen2.5-32B-Instruct-4bit"})
    assert r.status == FAIL
    assert "gemma-4-e4b-it-4bit" in r.detail
    assert "llm_intent_fast_model" in r.detail
    # There is no `omlx pull` subcommand — the remediation must not invent one.
    assert "omlx pull" not in r.fix
    assert "hf download" in r.fix


def test_omlx_models_none_configured_is_fine() -> None:
    assert check_omlx_models({}, set()).status == OK


# ── the anti-leak guarantee ──────────────────────────────────────────────

def test_doctor_never_reads_the_omlx_auth_block(tmp_path, monkeypatch) -> None:
    """oMLX's settings.json holds `auth.api_key` and `auth.secret_key`
    alongside the model directories we need. The collector must select only
    what it needs — never hand the parsed document to a caller to filter.

    This test plants a sentinel secret and asserts it appears nowhere in what
    doctor produces.
    """
    import json as _json

    from localai import doctor

    SENTINEL = "omlx-SENTINEL-DO-NOT-LEAK"
    models_root = tmp_path / "models"
    (models_root / "some-model").mkdir(parents=True)
    (models_root / "some-model" / "config.json").write_text("{}")

    settings = tmp_path / "settings.json"
    settings.write_text(
        _json.dumps(
            {
                "model": {"model_dirs": [str(models_root)]},
                "auth": {"api_key": SENTINEL, "secret_key": SENTINEL + "-2"},
            }
        )
    )
    monkeypatch.setattr(doctor, "OMLX_SETTINGS", settings)

    dirs = doctor._omlx_model_dirs()
    assert dirs == [models_root], "must return only the model directories"
    assert SENTINEL not in repr(dirs)

    present = doctor._omlx_present_models()
    assert present == {"some-model"}
    assert SENTINEL not in repr(present)

    # And nothing the checks render can carry it either.
    rendered = " ".join(
        r.render()
        for r in (
            check_omlx_server(401),
            check_omlx_models({"llm_remote_model": "some-model"}, present),
        )
    )
    assert SENTINEL not in rendered


def test_remote_endpoint_repr_redacts_the_api_key() -> None:
    """The agents' logs live in world-readable /tmp, are never rotated, and
    localai-logscan prints what it finds. A dataclass whose repr contains a
    credential is one stray log call away from putting it there."""
    from localai.llm_remote import RemoteEndpoint

    ep = RemoteEndpoint(url="http://127.0.0.1:5555", api_key="SECRET", model="m", source="test")
    assert "SECRET" not in repr(ep)
    assert "SECRET" not in f"{ep}"
    assert ep.api_key == "SECRET", "redaction must not break actual use"
