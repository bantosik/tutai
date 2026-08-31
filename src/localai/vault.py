"""Writing into a vault, with git as the undo mechanism.

The rule that makes this safe is narrower than it first looks. The obvious
one — refuse to write while the working tree is dirty — is both too strict
and beside the point: an Obsidian vault has a person editing in it, and
their unrelated half-finished note is no reason to block a class note from
landing.

What actually goes wrong is sweeping someone's uncommitted work into a
commit labelled as the machine's, so that reverting the run also reverts
their edit. So: **commit only the paths the run wrote**, and refuse only
when the *target* itself has uncommitted changes. Every other file in the
vault is untouched and unmentioned, and `git revert <sha>` undoes exactly
one run.

A vault without git still gets the write — it just gets no undo, which is
what makes such a write a pivot needing a human gate rather than a veto
window. `write_note` reports which happened; deciding is the caller's job.
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


class VaultWriteError(RuntimeError):
    """The write did not happen. Never raised after a commit lands."""


@dataclass
class WriteResult:
    path: Path
    committed: bool
    sha: str | None
    # True when the vault is not a git repo, so the write has no undo and
    # the caller owes the user a gate rather than a veto window.
    ungoverned: bool


def _git(root: Path, *args: str, check: bool = True) -> str:
    cp = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, timeout=30.0, check=False,
    )
    if check and cp.returncode != 0:
        raise VaultWriteError(
            f"git {' '.join(args)} failed: {(cp.stderr or cp.stdout).strip()[:300]}"
        )
    return cp.stdout


def is_git(root: Path) -> bool:
    cp = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True, text=True, timeout=10.0, check=False,
    )
    return cp.returncode == 0 and cp.stdout.strip() == "true"


def resolve_inside(root: Path, rel_path: str) -> Path:
    """Resolve `rel_path` under `root`, refusing anything that escapes.

    A skill supplies this path from a template it controls, so `../` is not
    hypothetical — a template with an unfilled placeholder can produce one
    by accident.
    """
    root = root.expanduser().resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise VaultWriteError(f"path escapes the vault: {rel_path!r}")
    if target == root:
        raise VaultWriteError("path resolves to the vault root")
    return target


def target_is_dirty(root: Path, target: Path) -> bool:
    """True when the target has uncommitted changes of its own.

    This is the only cleanliness question that matters: committing a file
    someone is midway through editing buries their work in a commit
    attributed to a run, and reverting the run then reverts them too.
    """
    out = _git(root, "status", "--porcelain", "--", str(target), check=False)
    return bool(out.strip())


def write_note(
    *,
    vault_root: Path,
    rel_path: str,
    content: str,
    message: str,
    overwrite: bool = False,
) -> WriteResult:
    """Write one note into a vault and commit exactly it.

    Refuses rather than clobbers when the note already exists: a workflow
    re-run should be a no-op, not a silent overwrite of something that may
    since have been edited by hand. Pass `overwrite=True` to mean it.
    """
    root = Path(vault_root).expanduser()
    if not root.is_dir():
        raise VaultWriteError(f"vault not found: {root}")
    target = resolve_inside(root, rel_path)

    if target.exists() and not overwrite:
        raise VaultWriteError(f"already exists: {target.relative_to(root.resolve())}")

    governed = is_git(root)
    if governed and target.exists() and target_is_dirty(root, target):
        raise VaultWriteError(
            f"{target.relative_to(root.resolve())} has uncommitted changes; "
            "committing it would bury them in this run's commit"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    # Temp-then-rename: a reader — Obsidian, a later stage — never sees a
    # partial note. Same discipline the transcript pipeline uses.
    tmp = target.parent / f".{target.name}.partial"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise VaultWriteError(f"cannot write {target}: {exc}") from exc

    if not governed:
        logger.warning("vault %s is not a git repo — write has no undo", root)
        return WriteResult(path=target, committed=False, sha=None, ungoverned=True)

    _git(root, "add", "--", str(target))
    # `--only <path>` so a person's staged work elsewhere is not swept in.
    # Without it this commit would contain whatever happened to be staged.
    cp = subprocess.run(
        ["git", "-C", str(root), "commit", "--only", "-m", message, "--", str(target)],
        capture_output=True, text=True, timeout=30.0, check=False,
    )
    if cp.returncode != 0:
        # Nothing to commit means the content was already there byte for
        # byte. The note is on disk and correct; that is a no-op, not a
        # failure.
        if "nothing to commit" in (cp.stdout + cp.stderr).lower():
            return WriteResult(path=target, committed=False, sha=None, ungoverned=False)
        raise VaultWriteError(f"commit failed: {(cp.stderr or cp.stdout).strip()[:300]}")
    sha = _git(root, "rev-parse", "HEAD").strip()
    return WriteResult(path=target, committed=True, sha=sha, ungoverned=False)
