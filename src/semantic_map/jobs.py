"""Background jobs: a persistent queue, one worker thread, live progress events.

Jobs are rows in SQLite, so queued or interrupted jobs resume after a restart (every job
kind is idempotent: re-scanning skips unchanged files by hash). Progress is pushed to
subscribers (the web UI's SSE stream) through the EventBus, throttled to a few per second.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
import traceback
from collections.abc import Callable

from .db import Database, now

log = logging.getLogger(__name__)


class EventBus:
    """Fan out events from worker threads to asyncio subscribers."""

    def __init__(self) -> None:
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subs.add((asyncio.get_running_loop(), q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = {s for s in self._subs if s[1] is not q}

    def publish(self, event: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            try:
                loop.call_soon_threadsafe(self._put, q, event)
            except RuntimeError:  # loop closed
                self.unsubscribe(q)

    @staticmethod
    def _put(q: asyncio.Queue, event: dict) -> None:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


class Cancelled(Exception):
    pass


class Progress:
    """Handed to a job function to report progress; raises Cancelled when asked to stop."""

    def __init__(self, runner: JobRunner, job_id: int) -> None:
        self.runner, self.job_id = runner, job_id
        self.total = self.done = 0
        self.current = ""
        self.errors: list[str] = []
        self._last = 0.0

    def set_total(self, total: int) -> None:
        self.total = total
        self.flush(force=True)

    def step(self, current: str = "", n: int = 1) -> None:
        self.done += n
        self.current = current
        self.flush()

    def note(self, current: str) -> None:
        self.current = current
        self.flush()

    def error(self, message: str) -> None:
        self.errors.append(message)
        log.warning("job %s: %s", self.job_id, message)

    def flush(self, force: bool = False) -> None:
        t = time.monotonic()
        if not force and t - self._last < 0.3:
            return
        self._last = t
        db = self.runner.db
        with db.tx() as c:
            c.execute("UPDATE jobs SET total=?, done=?, current=?, errors=? WHERE id=?",
                      (self.total, self.done, self.current, json.dumps(self.errors[-200:]),
                       self.job_id))
        if self.runner.cancel_requested(self.job_id):
            raise Cancelled()
        self.runner.publish(self.job_id)


JobFn = Callable[[dict, Progress], dict | None]


class JobRunner:
    def __init__(self, db: Database, events: EventBus) -> None:
        self.db, self.events = db, events
        self.handlers: dict[str, JobFn] = {}
        self._queue: queue.Queue[int] = queue.Queue()
        self._cancel: set[int] = set()
        self._thread: threading.Thread | None = None
        self.on_finish: Callable[[], None] | None = None

    def register(self, kind: str, fn: JobFn) -> None:
        self.handlers[kind] = fn

    def start(self) -> None:
        # Resume jobs interrupted by a shutdown, oldest first.
        with self.db.tx() as c:
            c.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        for row in self.db.all("SELECT id FROM jobs WHERE status='queued' ORDER BY id"):
            self._queue.put(row["id"])
        self._thread = threading.Thread(target=self._work, name="jobs", daemon=True)
        self._thread.start()

    def submit(self, kind: str, params: dict) -> int:
        with self.db.tx() as c:
            job_id = c.execute(
                "INSERT INTO jobs(kind, params, status, created_at) VALUES (?, ?, 'queued', ?)",
                (kind, json.dumps(params), now())).lastrowid
        if self._thread is not None:  # this process runs jobs; otherwise the indexer polls for it
            self._queue.put(job_id)
        self.publish(job_id)
        return job_id

    def cancel(self, job_id: int) -> None:
        self._cancel.add(job_id)
        with self.db.tx() as c:
            c.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE id=? AND status='queued'",
                      (now(), job_id))
        self.publish(job_id)

    def cancel_requested(self, job_id: int) -> bool:
        return job_id in self._cancel

    def get(self, job_id: int) -> dict | None:
        row = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if row:
            for key in ("params", "summary", "errors"):
                row[key] = json.loads(row[key]) if row[key] else None
        return row

    def publish(self, job_id: int) -> None:
        job = self.get(job_id)
        if job:
            self.events.publish({"type": "job", "job": job})

    def _next(self) -> int:
        """Next job id: from this process's queue, or - every 2 s - jobs other processes queued
        (a reader process may submit; only the indexer process runs jobs)."""
        while True:
            try:
                return self._queue.get(timeout=2)
            except queue.Empty:
                row = self.db.one("SELECT id FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
                if row:
                    return row["id"]

    def _work(self) -> None:
        while True:
            job_id = self._next()
            job = self.get(job_id)
            if not job or job["status"] != "queued":
                continue
            with self.db.tx() as c:
                c.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (now(), job_id))
            progress = Progress(self, job_id)
            status, summary = "done", None
            try:
                summary = self.handlers[job["kind"]](job["params"], progress)
            except Cancelled:
                status = "cancelled"
            except Exception as e:  # noqa: BLE001
                status = "failed"
                progress.error(f"{type(e).__name__}: {e}")
                log.error("job %s failed\n%s", job_id, traceback.format_exc())
            with self.db.tx() as c:
                c.execute("UPDATE jobs SET status=?, summary=?, total=?, done=?, current=?, "
                          "errors=?, finished_at=? WHERE id=?",
                          (status, json.dumps(summary) if summary is not None else None,
                           progress.total, progress.done, "", json.dumps(progress.errors[-200:]),
                           now(), job_id))
            self._cancel.discard(job_id)
            self.publish(job_id)
            # Jobs report {"changed": False} when they found nothing to do (e.g. a watcher
            # rescan after a no-op save); don't invalidate caches or notify the UI then.
            if self.on_finish and not (isinstance(summary, dict) and summary.get("changed") is False):
                self.on_finish()
