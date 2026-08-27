"""Inbox — persistent queue of background-skill results.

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
     "status": "new"}
    {"op": "update", "id": "...", "ts": "...", "status": "done",
     "starred": true}          # only the fields being changed
    {"op": "delete", "id": "...", "ts": "..."}

Reads fold the journal into current state. Single writer by design: the
menu app POSTs to the server's /inbox/add, only the server process
touches the file — no cross-process locking needed (mirrors the
annotations.jsonl arrangement).
"""

from __future__ import annotations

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
_MUTABLE_FIELDS = ("status", "starred", "note", "response", "exported")

VALID_STATUSES = ("new", "done", "archived")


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
    ) -> dict[str, Any]:
        """Append a new item and return it (with generated id)."""
        item = {
            "op": "add",
            "id": uuid.uuid4().hex[:12],
            "ts": _now_iso(),
            "skill": skill,
            "snippet": snippet,
            "transcript": transcript,
            "response": response,
            "status": "new",
            "starred": False,
        }
        if uid is not None:
            item["uid"] = uid
        self._append(item)
        return item

    def update(self, item_id: str, **changes: Any) -> bool:
        """Record a partial update. Returns False when the id is unknown
        or no valid change was supplied."""
        fields = {k: v for k, v in changes.items() if k in _MUTABLE_FIELDS}
        if "status" in fields and fields["status"] not in VALID_STATUSES:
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
                f.write(line + "\n")

    # ── reads ────────────────────────────────────────────────────────

    def items(self) -> list[dict[str, Any]]:
        """Fold the journal into current state, newest first."""
        folded: dict[str, dict[str, Any]] = {}
        try:
            with self._lock:
                raw = self._path.read_text(encoding="utf-8")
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
            elif op == "delete":
                folded.pop(item_id, None)
        return sorted(folded.values(), key=lambda i: i.get("ts", ""), reverse=True)
