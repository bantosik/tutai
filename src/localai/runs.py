"""In-flight workflow runs, so a click does not have to wait for one.

A generative workflow takes 30–120 seconds on the 32B. A button that
blocks for that long is not a button, so `POST /workflows/run` hands the
work to this registry and returns a run id immediately; the inbox polls
`/workflows/runs` to show what is happening.

**Nothing here is durable, deliberately.** The registry lives in the
server process and dies with it. That is not a gap waiting to be
plastered over with a lease — it is what makes the design safe without
one. The durable record of a run is the item's `stages` entry, written
by `run_workflow` when the run finishes. If the server dies mid-run,
the registry vanishes and the item is left with no stage record for that
workflow, which reads as *"this has not been done"* — which is true.
Nothing is stuck, nothing needs reclaiming, and the next click or pass
simply does it.

The alternative — moving items into a `running` lane — would leave a
crashed run's memos outside the library for ever, which is the same
mistake as marking a consumed memo `done`: it lets a transient position
in the machine eat a piece of a durable library.

**One worker.** Background generation is the class that must never crowd
out something a person is waiting on. A spoken command already runs
concurrently, bounded by `pipeline.MAX_CONCURRENT_COMMANDS`; this queue
is single-file so that clicking four offers queues four runs rather than
opening four 32B generations against one inference server. Proper
admission control across both classes is a separate job.

The one durability gap worth naming: a crash *between* the vault write
and the stage record leaves a note on disk that no item claims, and a
re-run would derive a fresh slug rather than overwriting it. That window
exists for the CLI too and is not made worse here.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

# How many finished runs stay visible. Enough to see what just happened
# on a page that polls; the durable history is `stages` on the items.
KEEP_FINISHED = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Run:
    """One attempt to run one workflow on one item's group."""

    id: str
    workflow: str
    item_id: str
    status: str                       # queued | running | ok | nothing | failed
    started: str = field(default_factory=_now)
    finished: str | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class RunRegistry:
    """Workflow runs in flight, and the last few that finished."""

    def __init__(self, keep_finished: int = KEEP_FINISHED) -> None:
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._keep = keep_finished

    def active_for(self, workflow: str, item_id: str) -> Run | None:
        """An identical run already in flight.

        A double click must not start a second generation of the same
        note — two runs racing to write one path is one wasted 32B pass
        and one confusing failure.
        """
        with self._lock:
            for run in self._runs.values():
                if (run.workflow == workflow and run.item_id == item_id
                        and run.status in ("queued", "running")):
                    return run
        return None

    def start(self, *, workflow: str, item_id: str,
              fn: Callable[[], int]) -> Run:
        """Queue `fn`, which returns how many groups it wrote.

        Zero written is `nothing`, not `failed`: a workflow that looked
        and declined — a reject pattern tripped, a note already there —
        has not gone wrong, and calling it a failure would put a red mark
        on the one outcome the reject list exists to produce.
        """
        run = Run(id=uuid.uuid4().hex[:12], workflow=workflow,
                  item_id=item_id, status="queued")
        with self._lock:
            self._runs[run.id] = run
            self._trim()
        threading.Thread(target=self._execute, args=(run, fn),
                         name=f"run-{workflow}", daemon=True).start()
        return run

    def _execute(self, run: Run, fn: Callable[[], int]) -> None:
        # Serialised against every other run: see the module docstring.
        with _WORKER:
            self._set(run, status="running")
            try:
                written = fn()
            except Exception as exc:                  # noqa: BLE001
                logger.exception("[runs] %s on %s failed", run.workflow, run.item_id)
                self._set(run, status="failed", finished=_now(),
                          detail=f"{type(exc).__name__}: {exc}"[:300])
                return
            self._set(run, status="ok" if written else "nothing", finished=_now(),
                      detail="" if written else "nothing was written — see the log")

    def _set(self, run: Run, **changes: Any) -> None:
        with self._lock:
            for k, v in changes.items():
                setattr(run, k, v)
            # Trimming on insert alone would let the list grow past `keep`
            # whenever runs finish after the last one started, which is
            # the normal case for a queue of one.
            if changes.get("finished"):
                self._trim()

    def _trim(self) -> None:
        finished = [r for r in self._runs.values() if r.finished]
        for run in finished[: max(0, len(finished) - self._keep)]:
            self._runs.pop(run.id, None)

    def snapshot(self) -> list[dict[str, Any]]:
        """Newest last, the order they were started in."""
        with self._lock:
            return [r.as_dict() for r in self._runs.values()]


# Process-wide, not per-registry: the point is that generation is
# single-file across the whole server, however many registries exist.
_WORKER = threading.Semaphore(1)
