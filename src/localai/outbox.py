"""Outboxes — labelled folders a skill or workflow drops a finished file into.

The inbox is where results wait for a person inside LocalAI. An outbox is
the opposite direction: a file leaves, and something else — a sync folder,
a printer script, another app's watch folder — takes it from there.

    # config.yaml                     # SKILL.md, under dispatch
    outboxes:                         output: outbox
      - label: print                  outbox: print
        path: ~/Outbox/print          filename: "{date}-{slug}.md"

A skill names a label, never a path. Where "print" lives is a fact about
one machine, and a skill carrying it could not move to another.

Three rules follow from not knowing who reads the folder:

- **Never overwrite.** The file already there may not have been picked up
  yet. A taken name gets `-2`, `-3`, …
- **Never show a partial file.** Written under a hidden name, then linked
  into place, so a watcher only ever sees a complete one.
- **Never create the folder.** A missing one is a typo or an unmounted
  disk, and creating it would report a delivery nobody will collect.
"""

from __future__ import annotations

import datetime
import os
import uuid
from pathlib import Path
from typing import Any

from localai.config import OutboxConfig
from localai.naming import slugify, title_of

# Unique to the second, so it works for a skill that declares no name.
DEFAULT_FILENAME = "{id}-{slug}.md"


class OutboxError(RuntimeError):
    """Nothing was delivered. The message is shown to the user as is."""


def writes_outbox(dispatch: dict[str, Any]) -> bool:
    return "outbox" in str(dispatch.get("output") or "")


def resolve(outboxes: list[OutboxConfig], dispatch: dict[str, Any]) -> OutboxConfig:
    """The outbox this dispatch names, checked to be usable.

    Callers do this *before* generating: a bad label should cost nothing,
    not a model call whose result then has nowhere to go.
    """
    label = str(dispatch.get("outbox") or "").strip()
    known = ", ".join(o.label for o in outboxes) or "none configured"
    if not label:
        raise OutboxError(f"skill names no outbox — set dispatch.outbox ({known})")
    box = next((o for o in outboxes if o.label == label), None)
    if box is None:
        raise OutboxError(f"unknown outbox {label!r} (configured: {known})")
    if not box.resolved_path.is_dir():
        raise OutboxError(f"outbox {label!r}: folder not found: {box.resolved_path}")
    return box


def filename_for(dispatch: dict[str, Any], content: str, *, fallback: str,
                 date: str = "", ident: str = "") -> str:
    """Render `dispatch.filename`. `date` and `ident` default to now; a
    workflow passes the recording's own.

    `{slug}` is the content's title, or `fallback` (the skill's name) when
    it has none — a translation has no heading, and that is no reason to
    refuse it.
    """
    now = datetime.datetime.now()
    name = str(dispatch.get("filename") or DEFAULT_FILENAME)
    for key, value in (
        ("date", date or now.strftime("%Y-%m-%d")),
        ("id", ident or now.strftime("%Y%m%d%H%M%S")),
        ("slug", slugify(title_of(content) or fallback)),
    ):
        name = name.replace("{" + key + "}", value)
    # Flat by design, and this is also what stops `../`.
    if not name or name.startswith(".") or "/" in name or "\0" in name:
        raise OutboxError(f"bad outbox filename: {name!r}")
    return name


def _place(tmp: Path, target: Path) -> bool:
    """Move `tmp` to `target` unless the name is taken. False if it is."""
    try:
        # link, not rename: rename replaces an existing file silently.
        os.link(tmp, target)
    except FileExistsError:
        return False
    except OSError:
        # exFAT and some network mounts have no hard links. Check-then-
        # rename leaves a tiny window, which beats not delivering.
        if target.exists():
            return False
        os.replace(tmp, target)
    return True


def deliver(box: OutboxConfig, name: str, content: str) -> Path:
    """Write `content` into the outbox; returns the path actually used.

    A name ending in `.pdf` gets the content rendered as Markdown; any
    other extension gets the text as it is."""
    # `[]` / `{}` is how the JSON skills say "nothing to work with".
    if content.strip() in ("", "[]", "{}"):
        raise OutboxError("nothing to write — the result is empty")
    root = box.resolved_path
    tmp = root / f".{uuid.uuid4().hex}.partial"
    stem, suffix = Path(name).stem, Path(name).suffix
    data = (content.rstrip() + "\n").encode("utf-8")
    if suffix.lower() == ".pdf":
        from localai.pdf import render_pdf
        try:
            data = render_pdf(content)
        except Exception as exc:
            raise OutboxError(f"cannot make a PDF: {exc}") from exc
    try:
        tmp.write_bytes(data)
        target, n = root / name, 2
        while not _place(tmp, target):
            target = root / f"{stem}-{n}{suffix}"
            n += 1
        return target
    except OSError as exc:
        raise OutboxError(f"cannot write to outbox {box.label!r}: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)
