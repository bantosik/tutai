"""Writing into a vault, with git as the undo mechanism.

The property under test is narrow and is the whole point: a run's commit
contains exactly what the run wrote, so `git revert` on it undoes the run
and nothing else. A person editing in the vault at the same time is the
normal case, not an error condition.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from localai.vault import VaultWriteError, resolve_inside, write_note


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=30)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(root), "config", k, v], check=True, timeout=30)
    (root / "seed.md").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, timeout=30)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "init"], check=True, timeout=30)
    return root


def _status(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                         capture_output=True, text=True, timeout=30, check=True)
    return [ln for ln in out.stdout.splitlines() if ln.strip()]


def _files_in_head(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True, text=True, timeout=30, check=True)
    return [ln for ln in out.stdout.splitlines() if ln.strip()]


# ── the core property ────────────────────────────────────────────────────

def test_commit_contains_only_what_the_run_wrote(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    # A person is midway through their own note, and has even staged it.
    (root / "mine.md").write_text("half a thought\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "mine.md"], check=True, timeout=30)

    res = write_note(vault_root=root, rel_path="class/2026-08-31-ines.md",
                     content="# Class\n", message="localai/run-1: class-note")
    assert res.committed and res.sha
    assert _files_in_head(root) == ["class/2026-08-31-ines.md"]
    # Their staged work is still staged, untouched and uncommitted.
    assert any("mine.md" in ln for ln in _status(root))


def test_revert_undoes_the_run_and_nothing_else(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    res = write_note(vault_root=root, rel_path="class/note.md",
                     content="# Class\n", message="localai/run-1: class-note")
    assert res.sha is not None
    subprocess.run(["git", "-C", str(root), "revert", "--no-edit", res.sha],
                   check=True, timeout=30, capture_output=True)
    assert not (root / "class" / "note.md").exists()
    assert (root / "seed.md").read_text() == "seed\n"


def test_a_dirty_target_is_refused(tmp_path: Path) -> None:
    # The one cleanliness question that matters: committing a file someone
    # is editing buries their work in a commit attributed to a run.
    root = _repo(tmp_path)
    (root / "seed.md").write_text("edited by hand\n", encoding="utf-8")
    with pytest.raises(VaultWriteError, match="uncommitted changes"):
        write_note(vault_root=root, rel_path="seed.md", content="machine\n",
                   message="m", overwrite=True)
    assert (root / "seed.md").read_text() == "edited by hand\n"


def test_an_unrelated_dirty_file_does_not_block(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "seed.md").write_text("edited by hand\n", encoding="utf-8")
    res = write_note(vault_root=root, rel_path="new.md", content="x\n", message="m")
    assert res.committed


# ── idempotence and overwrite ────────────────────────────────────────────

def test_existing_note_is_refused_not_clobbered(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    write_note(vault_root=root, rel_path="n.md", content="first\n", message="m")
    with pytest.raises(VaultWriteError, match="already exists"):
        write_note(vault_root=root, rel_path="n.md", content="second\n", message="m")
    assert (root / "n.md").read_text() == "first\n"


def test_identical_content_is_a_no_op_not_a_failure(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    write_note(vault_root=root, rel_path="n.md", content="same\n", message="m")
    res = write_note(vault_root=root, rel_path="n.md", content="same\n",
                     message="m", overwrite=True)
    assert res.committed is False
    assert res.ungoverned is False


# ── no git ───────────────────────────────────────────────────────────────

def test_a_vault_without_git_still_gets_the_write_but_no_undo(tmp_path: Path) -> None:
    # Reported rather than refused: it is what makes such a write a pivot
    # needing a gate instead of a veto window, and that is the caller's
    # decision to make.
    plain = tmp_path / "plain"
    plain.mkdir()
    res = write_note(vault_root=plain, rel_path="n.md", content="x\n", message="m")
    assert res.ungoverned is True
    assert res.committed is False
    assert (plain / "n.md").read_text() == "x\n"


# ── path safety ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", ["../escape.md", "a/../../escape.md", "/etc/passwd"])
def test_paths_that_escape_the_vault_are_refused(tmp_path: Path, bad: str) -> None:
    # Skills supply this from a template they control, so an unfilled
    # placeholder producing `../` is an accident waiting rather than an
    # attack.
    root = _repo(tmp_path)
    with pytest.raises(VaultWriteError, match="escapes the vault"):
        resolve_inside(root, bad)


def test_vault_root_itself_is_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with pytest.raises(VaultWriteError, match="vault root"):
        resolve_inside(root, ".")


def test_missing_vault_is_an_error_not_a_created_directory(tmp_path: Path) -> None:
    with pytest.raises(VaultWriteError, match="vault not found"):
        write_note(vault_root=tmp_path / "nope", rel_path="n.md",
                   content="x", message="m")


def test_nested_directories_are_created(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    res = write_note(vault_root=root, rel_path="a/b/c/n.md", content="x\n", message="m")
    assert res.committed
    assert (root / "a" / "b" / "c" / "n.md").exists()


def test_no_partial_file_is_left_behind(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    write_note(vault_root=root, rel_path="n.md", content="x\n", message="m")
    assert not list(root.glob("**/.*.partial"))
