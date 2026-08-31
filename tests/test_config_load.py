"""The YAML load path, and the `~` handling that goes with it.

`test_feedback_config.py` covers the dataclasses and `_dict_to_config`, but
not `load_config()` itself — the function every entry point calls first. A
failure here takes down both agents at startup.

Also pins `validate_model_paths`, which had a real bug: it compared raw
config strings against the filesystem without expanding `~`, so a stock
config (which writes `~/.local/share/localai/models/...`, as
config.example.yaml does) reported every model as missing. It had no callers
until localai-doctor, so nothing ever noticed.
"""

from __future__ import annotations

import yaml

from localai.config import AppConfig, get_config_path, load_config
from localai.models import validate_model_paths


def test_defaults_when_no_config_file(monkeypatch, tmp_path) -> None:
    """A fresh machine has no config.yaml. That must be a clean default,
    not a crash on first launch."""
    monkeypatch.setenv("LOCALAI_CONFIG", str(tmp_path / "absent.yaml"))
    assert isinstance(load_config(), AppConfig)


def test_empty_file_is_treated_as_defaults(monkeypatch, tmp_path) -> None:
    """`yaml.safe_load` returns None for an empty document — the `or {}` in
    load_config is what stops that becoming a TypeError."""
    p = tmp_path / "config.yaml"
    p.write_text("")
    monkeypatch.setenv("LOCALAI_CONFIG", str(p))
    assert isinstance(load_config(), AppConfig)


def test_values_round_trip_from_yaml(monkeypatch, tmp_path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"wake": {"threshold": 0.77}}))
    monkeypatch.setenv("LOCALAI_CONFIG", str(p))
    assert load_config().wake.threshold == 0.77


def test_partial_config_keeps_defaults_for_everything_else(monkeypatch, tmp_path) -> None:
    """Users write sparse configs; unspecified sections must not vanish."""
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"wake": {"threshold": 0.6}}))
    monkeypatch.setenv("LOCALAI_CONFIG", str(p))
    cfg = load_config()
    assert cfg.wake.threshold == 0.6
    assert cfg.models.whisper_model == AppConfig().models.whisper_model


def test_env_var_overrides_the_config_location(monkeypatch, tmp_path) -> None:
    target = tmp_path / "elsewhere.yaml"
    monkeypatch.setenv("LOCALAI_CONFIG", str(target))
    assert get_config_path() == target


def test_config_path_expands_tilde(monkeypatch) -> None:
    monkeypatch.setenv("LOCALAI_CONFIG", "~/somewhere/config.yaml")
    assert "~" not in str(get_config_path())


# ── validate_model_paths ─────────────────────────────────────────────────

def test_validate_expands_tilde(monkeypatch, tmp_path) -> None:
    """The regression: config.example.yaml writes model paths with `~`, and
    every consumer expands at point of use (llm.py, tts.py). The validator
    must too, or it reports present models as missing."""
    monkeypatch.setenv("HOME", str(tmp_path))
    model = tmp_path / "m.onnx"
    model.write_text("x")

    cfg = AppConfig()
    cfg.models.llm_model = ""
    cfg.models.tts_model = "~/m.onnx"
    cfg.models.tts_config = ""
    assert validate_model_paths(cfg) == []


def test_validate_reports_genuinely_missing_paths(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = AppConfig()
    cfg.models.llm_model = "~/not-there.gguf"
    cfg.models.tts_model = ""
    cfg.models.tts_config = ""
    missing = validate_model_paths(cfg)
    assert len(missing) == 1 and "not-there.gguf" in missing[0]


def test_validate_ignores_unset_paths() -> None:
    """An empty string means "not configured", not "missing"."""
    cfg = AppConfig()
    cfg.models.llm_model = ""
    cfg.models.tts_model = ""
    cfg.models.tts_config = ""
    assert validate_model_paths(cfg) == []


# ── vaults ───────────────────────────────────────────────────────────────

def test_vaults_load_from_yaml(tmp_path, monkeypatch) -> None:
    from localai.config import load_config
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "vaults:\n"
        "  - name: research\n"
        "    path: ~/research\n"
        "    description: what belongs here\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LOCALAI_CONFIG", str(cfg))
    vaults = load_config().vaults
    assert [v.name for v in vaults] == ["research"]
    assert vaults[0].describe() == "what belongs here"


def test_no_vaults_is_a_valid_state(tmp_path, monkeypatch) -> None:
    # A fresh install has nowhere to route, and a router must be able to
    # say so rather than being forced to pick a wrong home.
    from localai.config import load_config
    cfg = tmp_path / "config.yaml"
    cfg.write_text("models: {}\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAI_CONFIG", str(cfg))
    assert load_config().vaults == []


def test_vault_self_description_wins_over_config(tmp_path) -> None:
    # The description travels with the vault so it cannot drift from the
    # conventions the vault actually follows.
    from localai.config import VaultConfig
    vault = tmp_path / "v"
    (vault / ".localai").mkdir(parents=True)
    (vault / ".localai" / "vault.md").write_text("owned by the vault", encoding="utf-8")
    v = VaultConfig(name="v", path=str(vault), description="stale copy in config")
    assert v.describe() == "owned by the vault"


def test_undescribed_vault_describes_as_empty(tmp_path) -> None:
    from localai.config import VaultConfig
    v = VaultConfig(name="v", path=str(tmp_path))
    assert v.describe() == ""


def test_git_is_asked_not_configured(tmp_path) -> None:
    import subprocess
    from localai.config import VaultConfig

    plain = VaultConfig(name="plain", path=str(tmp_path))
    assert plain.exists()
    assert plain.is_git() is False

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=30)
    assert VaultConfig(name="repo", path=str(repo)).is_git() is True


def test_missing_vault_is_not_git_and_does_not_raise(tmp_path) -> None:
    from localai.config import VaultConfig
    v = VaultConfig(name="gone", path=str(tmp_path / "nope"))
    assert v.exists() is False
    assert v.is_git() is False


def test_frontmatter_description_is_what_a_router_sees(tmp_path) -> None:
    # The body is for whoever writes in the vault. Without the split,
    # folder layout and note-naming conventions end up in the routing
    # prompt, and descriptions are measurably load-bearing.
    from localai.config import VaultConfig
    vault = tmp_path / "v"
    (vault / ".localai").mkdir(parents=True)
    (vault / ".localai" / "vault.md").write_text(
        "---\nname: v\ndescription: what belongs here\n---\n\n"
        "# Conventions\n\nFiles go in class/YYYY-MM-DD.md\n",
        encoding="utf-8",
    )
    assert VaultConfig(name="v", path=str(vault)).describe() == "what belongs here"


def test_vault_md_without_frontmatter_falls_back_to_its_body(tmp_path) -> None:
    from localai.config import VaultConfig
    vault = tmp_path / "v"
    (vault / ".localai").mkdir(parents=True)
    (vault / ".localai" / "vault.md").write_text("just a paragraph", encoding="utf-8")
    assert VaultConfig(name="v", path=str(vault)).describe() == "just a paragraph"


def test_broken_frontmatter_degrades_to_the_body(tmp_path) -> None:
    # A vault.md someone is mid-edit must not take routing down.
    from localai.config import VaultConfig
    vault = tmp_path / "v"
    (vault / ".localai").mkdir(parents=True)
    (vault / ".localai" / "vault.md").write_text(
        "---\ndescription: [unclosed\n---\nbody text\n", encoding="utf-8"
    )
    assert "body text" in VaultConfig(name="v", path=str(vault)).describe()


def test_frontmatter_without_a_description_falls_back(tmp_path) -> None:
    from localai.config import VaultConfig
    vault = tmp_path / "v"
    (vault / ".localai").mkdir(parents=True)
    (vault / ".localai" / "vault.md").write_text(
        "---\nname: v\n---\nbody text\n", encoding="utf-8"
    )
    assert "body text" in VaultConfig(name="v", path=str(vault)).describe()
