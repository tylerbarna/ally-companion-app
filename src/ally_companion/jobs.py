"""Thread-safe asynchronous job execution engine with progress reporting and SSE queues."""

from __future__ import annotations

import contextlib
import inspect
import queue
import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, replace
from typing import Any

from .locks import LockLease, OperationLockedError, OperationLockManager
from .safety import local_iso_now as _now_local_iso
from .safety import plain_error

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})


class JobCancelledError(RuntimeError):
    """Raised when a running job observes a cooperative cancellation request."""


@dataclass
class JobRecord:
    job_id: str
    job_type: str
    status: str
    progress_pct: float = 0.0
    stage: str = "queued"
    message: str = ""
    bytes_done: int = 0
    bytes_total: int = 0
    created_at: str = ""
    finished_at: str | None = None
    result: Any = None
    error: str | None = None
    holder: str = "desktop_web"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProgressReporter:
    """Cooperative progress and cancellation handle passed into background job functions."""

    def __init__(
        self,
        manager: JobManager,
        job_id: str,
        cancel_event: threading.Event,
    ) -> None:
        self._manager = manager
        self.job_id = job_id
        self._cancel_event = cancel_event

    def update(
        self,
        pct: float | None = None,
        stage: str | None = None,
        message: str | None = None,
        bytes_done: int | None = None,
        bytes_total: int | None = None,
    ) -> None:
        """Publish updated job progress percentage, stage, message, or byte counters."""
        self._manager._update_progress(
            self.job_id,
            pct=pct,
            stage=stage,
            message=message,
            bytes_done=bytes_done,
            bytes_total=bytes_total,
        )

    def is_cancelled(self) -> bool:
        """Return True if cancellation has been requested for this job."""
        return self._cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        """Raise JobCancelledError if cancellation has been requested."""
        if self._cancel_event.is_set():
            raise JobCancelledError("Stopped.")


def _accepts_reporter(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        ):
            return True
    return False


class JobManager:
    """Manages background companion tasks, cooperative cancellation, and live event streams."""

    def __init__(
        self,
        *,
        lock_manager: OperationLockManager | None = None,
        max_history: int = 100,
        default_queue_size: int = 256,
    ) -> None:
        """Initialize a thread-safe JobManager.

        Args:
            lock_manager: Optional default OperationLockManager enforced across submitted jobs.
            max_history: Maximum completed/failed/cancelled job records kept in memory.
            default_queue_size: Default bounded capacity for each subscriber event queue.
        """
        self._default_lock_manager = lock_manager
        self._max_history = max(10, int(max_history))
        self._default_queue_size = max(8, int(default_queue_size))
        self._guard = threading.RLock()
        self._jobs: OrderedDict[str, JobRecord] = OrderedDict()
        self._cancel_events: dict[str, threading.Event] = {}
        self._subscribers: list[tuple[queue.Queue[dict[str, Any]], str | None]] = []
        self.closing_message = ""  # why no new work can start, once the app is about to close

    def _publish_unlocked(self, event_type: str, record: JobRecord) -> None:
        payload = {
            "event": event_type,
            "job_id": record.job_id,
            "job": record.to_dict(),
            "timestamp": _now_local_iso(),
        }
        for sub_q, filter_job_id in list(self._subscribers):
            if filter_job_id is not None and filter_job_id != record.job_id:
                continue
            try:
                sub_q.put_nowait(payload)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    sub_q.get_nowait()
                with contextlib.suppress(queue.Full):
                    sub_q.put_nowait(payload)

    def _prune_history_unlocked(self) -> None:
        if len(self._jobs) <= self._max_history:
            return
        removable = [
            jid
            for jid, rec in self._jobs.items()
            if rec.status in TERMINAL_JOB_STATUSES
        ]
        while len(self._jobs) > self._max_history and removable:
            old_id = removable.pop(0)
            self._jobs.pop(old_id, None)
            self._cancel_events.pop(old_id, None)

    def submit(
        self,
        job_type: str,
        fn: Callable[..., Any],
        *,
        holder: str = "desktop_web",
        lock_manager: OperationLockManager | None = None,
        needs_lock: bool = True,
    ) -> JobRecord:
        """Submit a background job, acquiring any configured operation lock immediately.

        Pass ``needs_lock=False`` for a job that only reads, so other work can run beside it.
        """
        if self.closing_message:
            raise OperationLockedError(self.closing_message)
        clean_type = (job_type or "task").strip() or "task"
        clean_holder = (holder or "desktop_web").strip() or "desktop_web"
        job_id = secrets.token_hex(8)
        eff_lock = lock_manager if lock_manager is not None else self._default_lock_manager
        lease: LockLease | None = None
        if eff_lock is not None and needs_lock:
            lease = eff_lock.acquire(clean_type, holder=clean_holder, job_id=job_id)

        cancel_event = threading.Event()
        record = JobRecord(
            job_id=job_id,
            job_type=clean_type,
            status="queued",
            progress_pct=0.0,
            stage="queued",
            message="",
            bytes_done=0,
            bytes_total=0,
            created_at=_now_local_iso(),
            finished_at=None,
            result=None,
            error=None,
            holder=clean_holder,
        )

        with self._guard:
            self._jobs[job_id] = record
            self._cancel_events[job_id] = cancel_event
            self._prune_history_unlocked()
            snapshot = replace(record)
            self._publish_unlocked("queued", snapshot)

        reporter = ProgressReporter(self, job_id, cancel_event)
        worker = threading.Thread(
            target=self._run_worker,
            args=(job_id, fn, reporter, cancel_event, lease),
            name=f"ally-job-{clean_type}-{job_id[:6]}",
            daemon=True,
        )
        try:
            worker.start()
        except Exception:
            if lease is not None:
                lease.release()
            raise
        return self.get(job_id) or snapshot

    def _run_worker(
        self,
        job_id: str,
        fn: Callable[..., Any],
        reporter: ProgressReporter,
        cancel_event: threading.Event,
        lease: LockLease | None,
    ) -> None:
        def _release_lease() -> None:
            nonlocal lease
            if lease is not None:
                lease.release()
                lease = None

        accepts_rep = _accepts_reporter(fn)
        try:
            early_cancel = False
            with self._guard:
                rec = self._jobs.get(job_id)
                if rec is None:
                    return
                if cancel_event.is_set() or rec.status == "cancelled":
                    early_cancel = True
                else:
                    rec.status = "running"
                    if rec.stage == "queued":
                        rec.stage = "running"
                    self._publish_unlocked("running", replace(rec))

            if early_cancel:
                _release_lease()
                with self._guard:
                    rec = self._jobs.get(job_id)
                    if rec is not None and rec.status != "cancelled":
                        rec.status = "cancelled"
                        rec.stage = "cancelled"
                        rec.message = rec.message or "Cancelled before execution."
                        rec.finished_at = rec.finished_at or _now_local_iso()
                        self._publish_unlocked("cancelled", replace(rec))
                return

            out = fn(reporter) if accepts_rep else fn()

            _release_lease()
            with self._guard:
                rec = self._jobs.get(job_id)
                if rec is None:
                    return
                rec.finished_at = _now_local_iso()
                if (not accepts_rep and cancel_event.is_set()) or rec.status == "cancelled":
                    if rec.status != "cancelled":
                        rec.status = "cancelled"
                        rec.stage = "cancelled"
                        if not rec.message:
                            rec.message = "Cancelled."
                        self._publish_unlocked("cancelled", replace(rec))
                else:
                    rec.status = "completed"
                    rec.progress_pct = 100.0
                    if rec.bytes_total > 0 and rec.bytes_done < rec.bytes_total:
                        rec.bytes_done = rec.bytes_total
                    rec.stage = "completed"
                    rec.result = out
                    self._publish_unlocked("completed", replace(rec))
        except JobCancelledError as exc:
            _release_lease()
            with self._guard:
                rec = self._jobs.get(job_id)
                if rec is not None and rec.status != "cancelled":
                    rec.status = "cancelled"
                    rec.stage = "cancelled"
                    rec.message = str(exc) or "Cancelled."
                    rec.finished_at = _now_local_iso()
                    self._publish_unlocked("cancelled", replace(rec))
        except Exception as exc:  # noqa: BLE001
            _release_lease()
            with self._guard:
                rec = self._jobs.get(job_id)
                if rec is not None and rec.status not in TERMINAL_JOB_STATUSES:
                    rec.finished_at = _now_local_iso()
                    rec.status = "failed"
                    rec.stage = "failed"
                    rec.error = plain_error(exc)
                    self._publish_unlocked("failed", replace(rec))
        finally:
            _release_lease()

    def _update_progress(
        self,
        job_id: str,
        *,
        pct: float | None = None,
        stage: str | None = None,
        message: str | None = None,
        bytes_done: int | None = None,
        bytes_total: int | None = None,
    ) -> None:
        with self._guard:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status in TERMINAL_JOB_STATUSES:
                return
            if bytes_total is not None:
                rec.bytes_total = max(0, int(bytes_total))
            if bytes_done is not None:
                rec.bytes_done = max(0, int(bytes_done))
            if pct is not None:
                rec.progress_pct = round(min(100.0, max(0.0, float(pct))), 2)
            elif bytes_done is not None and rec.bytes_total > 0:
                computed = (rec.bytes_done / rec.bytes_total) * 100.0
                rec.progress_pct = round(min(100.0, max(0.0, computed)), 2)
            if stage is not None:
                rec.stage = str(stage)
            if message is not None:
                rec.message = str(message)
            self._publish_unlocked("progress", replace(rec))

    def cancel(self, job_id: str) -> bool:
        """Request cooperative cancellation for a queued or running job."""
        with self._guard:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status in TERMINAL_JOB_STATUSES:
                return False
            ev = self._cancel_events.get(job_id)
            if ev is not None and ev.is_set():
                return False
            if ev is not None:
                ev.set()
            rec.message = rec.message or ("Cancelled before execution." if rec.status == "queued" else "Cancelling...")
            self._publish_unlocked("progress", replace(rec))
            return True

    def get(self, job_id: str) -> JobRecord | None:
        """Return a thread-safe snapshot copy of a job record, or None if not found."""
        with self._guard:
            rec = self._jobs.get(job_id)
            return replace(rec) if rec is not None else None

    def list_recent(self, limit: int = 25) -> list[JobRecord]:
        """Return up to ``limit`` most recent jobs ordered newest first."""
        cap = max(1, int(limit))
        with self._guard:
            records = [replace(rec) for rec in reversed(self._jobs.values())]
        return records[:cap]

    def subscribe(
        self,
        *,
        job_id: str | None = None,
        max_queue_size: int | None = None,
    ) -> queue.Queue[dict[str, Any]]:
        """Register and return a bounded thread-safe event queue for SSE/WebSocket streaming."""
        q_size = max(8, int(max_queue_size)) if max_queue_size is not None else self._default_queue_size
        sub_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=q_size)
        with self._guard:
            self._subscribers.append((sub_q, job_id))
            if job_id is not None and job_id in self._jobs:
                rec = replace(self._jobs[job_id])
                sub_q.put_nowait({
                    "event": rec.status,
                    "job_id": rec.job_id,
                    "job": rec.to_dict(),
                    "timestamp": _now_local_iso(),
                })
        return sub_q

    def unsubscribe(self, subscriber_queue: queue.Queue[dict[str, Any]]) -> None:
        """Unregister a previously subscribed event queue."""
        with self._guard:
            self._subscribers = [
                (q, jid) for (q, jid) in self._subscribers if q is not subscriber_queue
            ]

    @contextlib.contextmanager
    def subscription(
        self,
        *,
        job_id: str | None = None,
        max_queue_size: int | None = None,
    ) -> Iterator[queue.Queue[dict[str, Any]]]:
        """Context manager that subscribes to job events and automatically unsubscribes on exit."""
        sub_q = self.subscribe(job_id=job_id, max_queue_size=max_queue_size)
        try:
            yield sub_q
        finally:
            self.unsubscribe(sub_q)
