"""Inbox — durable, lane-structured store of skill and run output.

Any LLM skill with `output: inbox` lands here instead of interrupting the
user with a clipboard overwrite or a long notification. The flow it
serves: user copies a snippet while reading, speaks a command ("zrób
fiszkę", "wyjaśnij to", "sprawdź to"), keeps reading — the result waits
in the inbox for later review at http://127.0.0.1:8765/inbox.

Storage is an append-only JSONL journal at
`<data_logging.dir>/inbox.jsonl`, same directory as events.jsonl. Each
line is an op:

    {"op": "add",    "id": "...", "ts": "...", "skill": "...",
     "snippet": "...", "transcript": "...", "response": "...",
     "lane": "library", "read": false}
    {"op": "update", "id": "...", "ts": "...", "lane": "triage",
     "read": true}             # only the fields being changed
    {"op": "propose", "id": "...", "ts": "...", "workflow": "class-note",
     "proposed": true, "vault": "tango", "version": "a1b2c3d4"}
    {"op": "stage",  "id": "...", "ts": "...", "stage": "class-note",
     "status": "ok", "prompt_version": "a1b2c3d4", "model": "...",
     "run": "...", "output": "tango:class/2023-10-13.md"}
    {"op": "delete", "id": "...", "ts": "..."}

Three questions, three fields. `lane` says where the item sits, `read`
says whether the user has looked at it, and `stages` says what has
already been *done* to it. Collapsing the third into the first is the
mistake that produced this note: marking a memo `done` because a workflow
consumed it took it out of the library, where it belonged — a memo that
has been turned into a class note is still a memo, still searchable, for
ever. `lane` is position, not history.

Two fields, not one. `lane` says where the item sits in the machine;
`read` says whether the user has looked at it. The pre-lane `status`
field answered both questions at once, which is why an inbox full of
finished, durable skill output was indistinguishable from a backlog of
things waiting on someone. Nothing derives urgency from `read`; only
`lane` does.

Reads fold the journal into current state.

**Writers are no longer only the server.** That was true when the menu
app POSTed to /inbox/add and nothing else touched the file, and the
comment here used to say so — but `localai-workflow` opens the store
directly, and scheduling it as a pipeline stage turns an occasional
hand-run into a writer firing alongside the server every fifteen
minutes. So every append takes an exclusive `flock` and every read a
shared one.

Said plainly: **no failure was observed without it.** Eight processes
writing 70KB records concurrently produced no torn line, because a
single `write()` to a regular file opened `O_APPEND` is atomic here.
The lock is not a fix for that; it is the difference between safety
that is stated and safety that happens to hold — the latter breaks
silently the first time an op writes two lines, or the data dir sits on
a network mount, and it breaks as a line skipped on read with a
warning, indistinguishable from one that was always malformed.

The threading lock stays alongside it: flock is per open file
description, so two threads sharing one process would not see each
other through it.
"""

from __future__ import annotations

import fcntl
import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Fields an update op may change. Everything else (skill, snippet, ts)
# is immutable after add. `response` is mutable so the /inbox UI can fix
# up LLM output (e.g. edit flashcards before export). `exported` holds
# the ISO timestamp of the Anki export that included the item ("" /
# absent = never exported).
_MUTABLE_FIELDS = (
    "status", "lane", "read", "starred", "note", "response", "exported",
    # Set by triage: which vault this belongs to ("none" is a real answer,
    # not a failure) and whether it carries an idea at all. Mutable because
    # a better prompt should be able to revise a routing decision — the
    # item is the same item, the classifier is not.
    "vault", "gate",
)

# Where an item sits in the machine. The vocabulary is deliberately
# complete rather than grown as features land: ops carrying a lane are
# permanent in an append-only journal, so adding a value later is cheap
# but *renaming* one means migrating history.
#
#   library  durable skill output. Terminal, unbounded, searchable. The
#            default, and today the only lane anything writes.
#   triage   an open decision belonging to the user. Bounded and counted
#            — this is the depth admission control keys on.
#   running  a run is in flight; carries an owner and a deadline.
#   review   a run produced something and a veto window is open.
#   done / failed
#            terminal outcomes of a decision or a run.
#   lapsed   aged out of `triage` without being acted on. Recorded, not
#            deleted: the lapse rate per workflow is the signal that a
#            workflow proposes work nobody wants.
VALID_LANES = (
    "library", "triage", "running", "review", "done", "failed", "lapsed",
)

# What produced an item. Drives the provenance glyph in the UI and, once
# agents propose work, the difference between "I asked for this" and
# "something offered it". Listed complete for the same reason lanes are.
#
#   skill  a skill ran — spoken, or pressed on the deck
#   memo   ingested from outside; a voice memo transcript today
#   agent  proposed by a run rather than asked for by a person
VALID_SOURCES = ("skill", "memo", "agent")

# `agent` is load-bearing beyond provenance: it is how the system stays
# terminating. A workflow that reads inbox items and writes an inbox item
# would otherwise consume its own output for ever, so nothing that writes
# to the inbox may consume an `agent` item. That rule lives in code
# (workflows.selectable) rather than in a config field, because a
# configurable loop guard is a footgun with a switch on it.

# What a proposal record may carry. A proposal says "this operation
# applies to this item" — an offer, never an action. `proposed: false` is
# recorded as deliberately as true: without it every pass re-asks every
# question it has already answered.
_PROPOSAL_FIELDS = ("ts", "proposed", "vault", "version", "why")

# What a stage record may carry. `prompt_version` is derived from the
# prompt text rather than declared, so it cannot go stale: change the
# prompt and the version changes with it, which is what makes "which
# items predate this prompt" answerable at all.
# `seconds` and `chars` are what the run cost. The run registry knows both
# and dies with the server process, so without recording them here the
# spread between a workflow that took 8s and one that took 704s is
# unanswerable an hour later — and that spread is the main thing worth
# knowing about a generative workflow.
_STAGE_FIELDS = ("ts", "run", "status", "prompt_version", "model", "output",
                 "detail", "seconds", "chars")
VALID_STAGE_STATUSES = ("ok", "rejected", "failed")

# Pre-lane items carry only `status`. Everything the old inbox held was
# durable skill output, so every legacy status maps to `library`; the
# seen/unseen half of what `status` meant becomes `read`.
#
# Derived on read rather than migrated with update ops. No transition
# ever happened — these items were always library items and the store
# lacked a word for it — so writing one would record an event that did
# not occur in a journal whose whole value is that it did not.
VALID_STATUSES = ("new", "done", "archived")  # legacy: still read, no longer written
_LEGACY_STATUS_LANE: dict[str, tuple[str, bool]] = {
    "new": ("library", False),
    "done": ("library", True),
    "archived": ("library", True),
}


def _with_lane(item: dict[str, Any]) -> dict[str, Any]:
    """Supply `lane`/`read`/`source` for items written before they existed.

    Explicit values always win — this only fills what is absent, so an
    item deliberately marked unread stays unread even though its legacy
    `status` says "done".
    """
    item.setdefault("source", "skill")
    item.setdefault("stages", {})
    item.setdefault("proposals", {})
    item.setdefault("derived_from", [])
    if "lane" in item and "read" in item:
        return item
    lane, read = _LEGACY_STATUS_LANE.get(
        str(item.get("status", "")), ("library", False)
    )
    item.setdefault("lane", lane)
    item.setdefault("read", read)
    return item


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class InboxStore:
    def __init__(self, base_dir: str | Path) -> None:
        self._base = Path(base_dir).expanduser()
        self._path = self._base / "inbox.jsonl"
        self._lock = threading.Lock()
        self._base.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    # ── writes ───────────────────────────────────────────────────────

    def add(
        self,
        *,
        skill: str,
        snippet: str,
        transcript: str,
        response: str,
        uid: int | None = None,
        lane: str = "library",
        source: str = "skill",
        content_hash: str | None = None,
        meta: dict[str, Any] | None = None,
        derived_from: list[str] | None = None,
    ) -> dict[str, Any]:
        """Append a new item and return it (with generated id).

        `lane` defaults to `library` because that is what a skill sink
        produces: a durable result, terminal on arrival. Callers that
        enqueue a decision pass `triage` explicitly.

        `content_hash` is what makes an item re-derivable. Later stages
        key their output on (content_hash, stage, prompt_version, model)
        so a changed prompt can be re-run over history without redoing
        the expensive stable work — transcription in particular, which
        stays keyed on its own source file and is never touched again.
        Set it at the point the content enters the system; `id` is
        random and says nothing about what the item holds.

        `meta` is free-form provenance for the source that produced the
        item (a memo's filename, duration, detected language). The store
        never interprets it.

        `derived_from` is the ids this item was produced from — the edge
        that makes a derivation traceable in both directions, so "what
        did this proposal come from" and "what has been made out of this
        memo" are both answerable. Immutable after add: a derivation that
        could be rewritten is not a record of anything.
        """
        if lane not in VALID_LANES:
            raise ValueError(f"unknown lane: {lane!r} (expected one of {VALID_LANES})")
        if source not in VALID_SOURCES:
            raise ValueError(f"unknown source: {source!r} (expected one of {VALID_SOURCES})")
        item = {
            "op": "add",
            "id": uuid.uuid4().hex[:12],
            "ts": _now_iso(),
            "skill": skill,
            "snippet": snippet,
            "transcript": transcript,
            "response": response,
            "lane": lane,
            "read": False,
            "starred": False,
            "source": source,
        }
        if content_hash:
            item["content_hash"] = content_hash
        if derived_from:
            item["derived_from"] = list(derived_from)
        if meta:
            item["meta"] = meta
        if uid is not None:
            item["uid"] = uid
        self._append(item)
        return item

    def record_stage(
        self,
        item_id: str,
        *,
        stage: str,
        status: str,
        run: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
        output: str | None = None,
        detail: str | None = None,
        seconds: float | None = None,
        chars: int | None = None,
    ) -> bool:
        """Record that a stage ran against this item.

        Failures are recorded too, and deliberately: "class-note tried
        this and refused it" is a different state from "class-note has
        not looked at this", and only the first tells you a prompt needs
        work. Re-running a stage overwrites its entry in the folded view
        while leaving every attempt in the journal.
        """
        if not stage or status not in VALID_STAGE_STATUSES:
            return False
        if item_id not in {i["id"] for i in self.items()}:
            return False
        rec: dict[str, Any] = {
            "op": "stage", "id": item_id, "ts": _now_iso(),
            "stage": stage, "status": status,
        }
        for key, value in (("run", run), ("prompt_version", prompt_version),
                           ("model", model), ("output", output),
                           ("detail", detail), ("seconds", seconds),
                           ("chars", chars)):
            if value:
                rec[key] = value
        self._append(rec)
        return True

    def record_proposal(
        self,
        item_id: str,
        *,
        workflow: str,
        proposed: bool,
        vault: str | None = None,
        version: str | None = None,
        why: str | None = None,
    ) -> bool:
        """Record whether a workflow applies to this item.

        An offer, not an action: nothing runs because a proposal exists.
        A workflow that produces something is started by a person, so this
        is the annotation they choose from.
        """
        if not workflow or item_id not in {i["id"] for i in self.items()}:
            return False
        rec: dict[str, Any] = {
            "op": "propose", "id": item_id, "ts": _now_iso(),
            "workflow": workflow, "proposed": bool(proposed),
        }
        for key, value in (("vault", vault), ("version", version), ("why", why)):
            if value:
                rec[key] = value
        self._append(rec)
        return True

    def find_by_content_hash(self, content_hash: str) -> dict[str, Any] | None:
        """The existing item for this content, if any. Ingest uses it so a
        lost stage ledger re-ingests nothing: the ledger is the fast path,
        the hash is the one that cannot drift."""
        for item in self.items():
            if item.get("content_hash") == content_hash:
                return item
        return None

    def update(self, item_id: str, **changes: Any) -> bool:
        """Record a partial update. Returns False when the id is unknown
        or no valid change was supplied."""
        fields = {k: v for k, v in changes.items() if k in _MUTABLE_FIELDS}
        if "status" in fields and fields["status"] not in VALID_STATUSES:
            return False
        if "lane" in fields and fields["lane"] not in VALID_LANES:
            return False
        if "read" in fields and not isinstance(fields["read"], bool):
            return False
        if not fields or item_id not in {i["id"] for i in self.items()}:
            return False
        self._append({"op": "update", "id": item_id, "ts": _now_iso(), **fields})
        return True

    def mark_exported(self, ids: list[str]) -> int:
        """Stamp items as included in an export batch (one timestamp for
        the whole batch). Unknown ids are skipped. Returns count marked."""
        known = {i["id"] for i in self.items()}
        ts = _now_iso()
        marked = 0
        for item_id in ids:
            if item_id in known:
                self._append(
                    {"op": "update", "id": item_id, "ts": ts, "exported": ts}
                )
                marked += 1
        return marked

    def delete(self, item_id: str) -> bool:
        if item_id not in {i["id"] for i in self.items()}:
            return False
        self._append({"op": "delete", "id": item_id, "ts": _now_iso()})
        return True

    def _append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self._path.open("a", encoding="utf-8") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                f.write(line + "\n")
                f.flush()

    # ── reads ────────────────────────────────────────────────────────

    def items(self) -> list[dict[str, Any]]:
        """Fold the journal into current state, newest first."""
        folded: dict[str, dict[str, Any]] = {}
        try:
            with self._lock, self._path.open("r", encoding="utf-8") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                raw = f.read()
        except FileNotFoundError:
            return []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("inbox.jsonl: skipping malformed line")
                continue
            op, item_id = rec.get("op"), rec.get("id")
            if not item_id:
                continue
            if op == "add":
                rec.pop("op", None)
                folded[item_id] = rec
            elif op == "update" and item_id in folded:
                folded[item_id].update(
                    {k: rec[k] for k in _MUTABLE_FIELDS if k in rec}
                )
            elif op == "propose" and item_id in folded:
                workflow = rec.get("workflow")
                if workflow:
                    folded[item_id].setdefault("proposals", {})[str(workflow)] = {
                        k: rec[k] for k in _PROPOSAL_FIELDS if k in rec
                    }
            elif op == "stage" and item_id in folded:
                stage = rec.get("stage")
                if stage:
                    # Newest run of a stage is the current truth; every
                    # attempt stays in the journal behind it.
                    folded[item_id].setdefault("stages", {})[str(stage)] = {
                        k: rec[k] for k in _STAGE_FIELDS if k in rec
                    }
            elif op == "delete":
                folded.pop(item_id, None)
        return sorted(
            (_with_lane(i) for i in folded.values()),
            key=lambda i: i.get("ts", ""),
            reverse=True,
        )
