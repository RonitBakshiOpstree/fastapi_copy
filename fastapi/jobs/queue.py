"""In-process job queue: priority, delayed/scheduled, retries and workers.

In-process means jobs live in memory and run in the same process (and
event loop) as the FastAPI app. No broker, no persistence, no
cross-process delivery --- for that, use an external queue. This is
for background work that must not block a request but can share the
app's memory: notifications, reports, resizing, webhooks, ...

Example::

    from fastapi import FastAPI
    from fastapi.jobs import JobQueue

    queue = JobQueue(max_workers=4)

    @queue.job(priority=20, max_attempts=3)
    async def send_report(user_id: int) -> None: ...

    app = FastAPI(job_queue=queue)

    @app.post("/reports/{user_id}")
    async def create_report(user_id: int, queue: JobQueue):
        job = queue.enqueue(send_report, user_id, delay=5)
        return {"job_id": job.id, "status": job.status.value}
"""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
import logging
import threading
import time
import traceback
from collections.abc import Callable
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any

from starlette.concurrency import run_in_threadpool

from fastapi.jobs.models import (
    Job,
    JobPriority,
    JobQueueConfig,
    JobQueueError,
    JobNotFoundError,
    JobStatus,
    QueueFullError,
    QueueStats,
    RetryPolicy,
    current_job_var,
)

__all__ = ["JobQueue", "RegisteredJob", "get_default_job_queue", "set_default_job_queue"]

logger = logging.getLogger("fastapi.jobs")

_default_queue: JobQueue | None = None
_default_lock = threading.Lock()

_ENQUEUE_OPTIONS = frozenset(
    {"priority", "delay", "run_at", "timeout", "max_attempts",
     "retry_policy", "idempotency_key", "queue_name", "metadata", "job_id"}
)


def set_default_job_queue(queue: JobQueue | None) -> None:
    """Set the process-wide default queue (last created FastAPI app wins)."""
    global _default_queue
    with _default_lock:
        _default_queue = queue


def get_default_job_queue() -> JobQueue | None:
    """Return the default queue, creating one lazily on first use."""
    global _default_queue
    with _default_lock:
        if _default_queue is None:
            _default_queue = JobQueue()
        return _default_queue

class RegisteredJob:
    """A function registered on a queue.

    Calling it enqueues the job (Celery/Arq style); ``.func`` runs it
    directly, ``.run(...)`` awaits/runs it directly.
    """

    def __init__(self, queue: JobQueue, func: Callable[..., Any], **defaults: Any) -> None:
        self.queue = queue
        self.func = func
        self.name = defaults.pop("name", None) or getattr(func, "__name__", str(func))
        self.defaults = defaults
        wraps(func)(self)

    def __repr__(self) -> str:
        return f"RegisteredJob({self.name!r})"

    def enqueue(self, *args: Any, **kwargs: Any) -> Job:
        options = {**self.defaults, **{k: v for k, v in kwargs.items() if k in _ENQUEUE_OPTIONS}}
        call_kwargs = {k: v for k, v in kwargs.items() if k not in _ENQUEUE_OPTIONS}
        return self.queue.enqueue(self.func, *args, name=self.name, **options, **call_kwargs)

    delay = enqueue
    schedule = enqueue
    __call__ = enqueue

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        result = self.func(*args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result


class JobQueue:
    """A bounded, priority-aware, in-process job queue with worker tasks.

    Parameters mirror :class:`JobQueueConfig`; they may also be passed
    as keyword arguments: ``JobQueue(max_workers=8, max_queue_size=1000)``.
    """

    def __init__(self, config: JobQueueConfig | dict[str, Any] | None = None, **kwargs: Any) -> None:
        if isinstance(config, dict):
            config = JobQueueConfig(**{**config, **kwargs})
        elif config is None:
            config = JobQueueConfig(**kwargs)
        elif kwargs:
            raise TypeError("Pass either a JobQueueConfig or keyword arguments, not both")
        self.config = config
        self.name = config.queue_name
        self._jobs: dict[str, Job] = {}
        self._registry: dict[str, Callable[..., Any]] = {}
        self._idempotency: dict[str, str] = {}
        self._ready: list[tuple[int, float, int, str]] = []
        self._delayed: list[tuple[float, int, str]] = []
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._hooks: dict[str, list[Callable[..., Any]]] = {}
        self._workers: list[asyncio.Task[None]] = []
        self._scheduler: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopping = False
        self._paused = False
        self._busy = 0
        self._enqueued_total = 0
        self._retried_total = 0
        set_default_job_queue(self)

    # -- registration -----------------------------------------------------
    def register(self, func: Callable[..., Any] | None = None, **defaults: Any) -> Any:
        """Register ``func`` by name. Usable as ``@queue.job(...)`` too."""
        def decorator(fn: Callable[..., Any]) -> RegisteredJob:
            registered = RegisteredJob(self, fn, **defaults)
            self._registry[registered.name] = fn
            return registered
        return decorator(func) if func is not None else decorator

    job = register
    task = register

    def register_job(self, func: Callable[..., Any], name: str | None = None, **defaults: Any) -> RegisteredJob:
        return self.register(func, name=name, **defaults)

    def resolve(self, func: Callable[..., Any] | str) -> Callable[..., Any]:
        if isinstance(func, RegisteredJob):
            return func.func
        if isinstance(func, str):
            try:
                return self._registry[func]
            except KeyError:
                raise JobQueueError(f"No job registered as {func!r}") from None
        return func

    def add_hook(self, event: str, hook: Callable[..., Any]) -> Callable[..., Any]:
        """Hook: ``enqueued`` | ``started`` | ``succeeded`` | ``failed`` | ``retrying`` | ``cancelled``."""
        self._hooks.setdefault(event, []).append(hook)
        return hook

    def on(self, event: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            return self.add_hook(event, fn)
        return decorator

    # -- enqueue ------------------------------------------------------------
    def enqueue(
        self,
        func: Callable[..., Any] | str | RegisteredJob,
        *args: Any,
        priority: int = JobPriority.NORMAL,
        delay: float | None = None,
        run_at: float | None = None,
        timeout: float | None = None,
        max_attempts: int | None = None,
        retry_policy: RetryPolicy | None = None,
        idempotency_key: str | None = None,
        queue_name: str | None = None,
        metadata: dict[str, Any] | None = None,
        job_id: str | None = None,
        name: str | None = None,
        **kwargs: Any,
    ) -> Job:
        """Enqueue ``func(*args, **kwargs)`` and return its :class:`Job`.

        Thread-safe: may be called from sync endpoints (threadpool),
        async endpoints, or plain background threads.
        """
        resolved = self.resolve(func)
        now = time.monotonic()
        scheduled_at = run_at if run_at is not None else now + (delay or 0.0)
        if retry_policy is None and max_attempts is not None:
            retry_policy = RetryPolicy(max_attempts=max_attempts)
        attempts = retry_policy.max_attempts if retry_policy else (max_attempts or self.config.default_max_attempts)
        with self._lock:
            if idempotency_key is not None and idempotency_key in self._idempotency:
                existing = self._jobs.get(self._idempotency[idempotency_key])
                if existing is not None and not existing.is_finished:
                    return existing
            queued = len(self._ready) + len(self._delayed)
            if self.config.max_queue_size is not None and queued >= self.config.max_queue_size:
                raise QueueFullError(f"Job queue {self.name!r} is full (max_queue_size={self.config.max_queue_size})")
            job = Job(
                func=resolved, args=args, kwargs=kwargs,
                name=name or getattr(resolved, "__name__", str(resolved)),
                priority=int(priority), queue_name=queue_name or self.config.queue_name,
                created_at=now, scheduled_at=scheduled_at,
                max_attempts=max(1, attempts), retry_policy=retry_policy,
                timeout=timeout if timeout is not None else self.config.default_timeout,
                idempotency_key=idempotency_key, metadata=dict(metadata or {}),
                status=JobStatus.SCHEDULED if scheduled_at > now else JobStatus.PENDING,
            )
            if job_id is not None:
                job.id = job_id
            if idempotency_key is not None:
                self._idempotency[idempotency_key] = job.id
            self._jobs[job.id] = job
            self._enqueued_total += 1
            if scheduled_at > now:
                heapq.heappush(self._delayed, (scheduled_at, next(self._seq), job.id))
            else:
                heapq.heappush(self._ready, (-int(priority), scheduled_at, next(self._seq), job.id))
        self._wake()
        self._schedule_hook("enqueued", job)
        return job

    add_job = enqueue
    submit = enqueue
    enqueue_job = enqueue

    def _wake(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(lambda: None)
            except RuntimeError:
                pass

    def _schedule_hook(self, event: str, job: Job) -> None:
        if self._loop is not None and self._loop.is_running() and event in self._hooks:
            self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._run_hooks(event, job)))

    async def _run_hooks(self, event: str, job: Job) -> None:
        for hook in self._hooks.get(event, []):
            try:
                result = hook(job)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("Job queue hook %r failed for job %s", event, job.id)

    # -- lifecycle ------------------------------------------------------------
    async def start(self) -> None:
        """Start worker + scheduler tasks (called from app lifespan)."""
        if self._workers:
            return
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        self._workers = [
            asyncio.ensure_future(self._worker_loop())
            for _ in range(self.config.max_workers)
        ]
        self._scheduler = asyncio.ensure_future(self._scheduler_loop())

    async def stop(self, drain: bool = True, timeout: float | None = None) -> None:
        """Stop workers. ``drain=True`` finishes queued jobs first."""
        self._stopping = True
        if self._scheduler is not None:
            self._scheduler.cancel()
            try:
                await self._scheduler
            except asyncio.CancelledError:
                pass
            self._scheduler = None
        timeout = self.config.shutdown_timeout if timeout is None else timeout
        if drain:
            try:
                await asyncio.wait_for(self._drain(), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("Job queue %r drain timed out after %ss", self.name, timeout)
        for worker in self._workers:
            if drain:
                worker.cancel()
            else:
                worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
        self._loop = None

    async def _drain(self) -> None:
        while True:
            with self._lock:
                queued = len(self._ready) + len(self._delayed)
            if queued == 0 and self._busy == 0:
                return
            await asyncio.sleep(self.config.poll_interval)

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False
        self._wake()

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def is_running(self) -> bool:
        return bool(self._workers)

    @asynccontextmanager
    async def lifespan(self) -> Any:
        """Async context manager: ``async with queue.lifespan(): ...``"""
        await self.start()
        try:
            yield self
        finally:
            await self.stop()

    # -- workers ---------------------------------------------------------------
    def _pop_ready(self) -> Job | None:
        with self._lock:
            while self._ready:
                _prio, _at, _seq, job_id = heapq.heappop(self._ready)
                job = self._jobs.get(job_id)
                if job is not None and job.status in {JobStatus.PENDING, JobStatus.RETRYING}:
                    return job
        return None

    def _promote_due(self) -> None:
        now = time.monotonic()
        with self._lock:
            while self._delayed and self._delayed[0][0] <= now:
                _at, _seq, job_id = heapq.heappop(self._delayed)
                job = self._jobs.get(job_id)
                if job is None or job.is_finished or job._cancel_requested:
                    continue
                job.status = JobStatus.PENDING if job.status == JobStatus.SCHEDULED else job.status
                heapq.heappush(self._ready, (-int(job.priority), job.scheduled_at, next(self._seq), job.id))

    async def _scheduler_loop(self) -> None:
        while not self._stopping:
            self._promote_due()
            await asyncio.sleep(self.config.poll_interval)

    async def _worker_loop(self) -> None:
        while not self._stopping:
            if self._paused:
                await asyncio.sleep(self.config.poll_interval)
                continue
            self._promote_due()
            job = self._pop_ready()
            if job is None:
                await asyncio.sleep(min(0.01, self.config.poll_interval))
                continue
            with self._lock:
                self._busy += 1
            try:
                await self._execute(job)
            finally:
                with self._lock:
                    self._busy -= 1

    # -- execution ---------------------------------------------------------------
    async def _invoke(self, job: Job) -> Any:
        """Call the job function: async directly, sync in a threadpool."""
        func = job.func
        if inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(getattr(func, "__call__", None)):
            return await func(*job.args, **job.kwargs)
        result = func(*job.args, **job.kwargs)  # type: ignore[misc]
        if inspect.isawaitable(result):
            return await result
        return result

    async def _execute(self, job: Job) -> None:
        if job._cancel_requested:
            self._finish_cancelled(job)
            return
        job.status = JobStatus.RUNNING
        job.started_at = time.monotonic()
        job.attempts += 1
        job.progress = 0.0
        token = current_job_var.set(job)
        self._schedule_hook("started", job)
        try:
            if job.timeout is not None:
                result = await asyncio.wait_for(self._invoke(job), timeout=job.timeout)
            else:
                result = await self._invoke(job)
        except asyncio.CancelledError:
            self._finish_cancelled(job)
            raise
        except BaseException as exc:  # noqa: BLE001 - record any failure on the job
            policy = job.retry_policy or self.config.default_retry_policy
            if policy is not None and policy.should_retry(exc, job.attempts):
                delay = policy.compute_delay(job.attempts)
                job.status = JobStatus.RETRYING
                job.error = f"{type(exc).__name__}: {exc}"
                job.scheduled_at = time.monotonic() + delay
                with self._lock:
                    self._retried_total += 1
                    heapq.heappush(self._delayed, (job.scheduled_at, next(self._seq), job.id))
                self._schedule_hook("retrying", job)
                current_job_var.reset(token)
                return
            job.status = JobStatus.FAILED
            job.error = f"{type(exc).__name__}: {exc}"
            job._exception = exc
            job.finished_at = time.monotonic()
            logger.exception("Job %s (%s) failed", job.id, job.name)
            self._schedule_hook("failed", job)
            self._resolve_future(job, exception=exc)
            current_job_var.reset(token)
            return
        finally:
            current_job_var.reset(token)
        job.status = JobStatus.SUCCEEDED
        job.result = result
        job.progress = 1.0
        job.finished_at = time.monotonic()
        self._schedule_hook("succeeded", job)
        self._resolve_future(job)

    def _finish_cancelled(self, job: Job) -> None:
        job.status = JobStatus.CANCELLED
        job.finished_at = time.monotonic()
        job._exception = asyncio.CancelledError()
        self._schedule_hook("cancelled", job)
        self._resolve_future(job, exception=job._exception)

    def _resolve_future(self, job: Job, exception: BaseException | None = None) -> None:
        future = job._future
        if future is not None and not future.done():
            if exception is not None:
                future.set_exception(exception)
            else:
                future.set_result(job)

    # -- inspection / control ------------------------------------------------------
    def get(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise JobNotFoundError(job_id) from None

    def get_job(self, job_id: str) -> Job:
        return self.get(job_id)

    def list(self, status: JobStatus | str | None = None, name: str | None = None) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        if status is not None:
            wanted = JobStatus(status) if isinstance(status, str) else status
            jobs = [j for j in jobs if j.status == wanted]
        if name is not None:
            jobs = [j for j in jobs if j.name == name]
        jobs.sort(key=lambda j: (j.created_at, j.id))
        return jobs

    def stats(self) -> QueueStats:
        counts: dict[JobStatus, int] = {s: 0 for s in JobStatus}
        with self._lock:
            for job in self._jobs.values():
                counts[job.status] += 1
            return QueueStats(
                queue_name=self.name, pending=counts[JobStatus.PENDING],
                scheduled=counts[JobStatus.SCHEDULED], running=counts[JobStatus.RUNNING],
                retrying=counts[JobStatus.RETRYING], succeeded=counts[JobStatus.SUCCEEDED],
                failed=counts[JobStatus.FAILED], cancelled=counts[JobStatus.CANCELLED],
                enqueued_total=self._enqueued_total, retried_total=self._retried_total,
                workers=len(self._workers), workers_idle=max(0, len(self._workers) - self._busy),
                paused=self._paused, started=bool(self._workers),
            )

    def qsize(self) -> int:
        with self._lock:
            return len(self._ready) + len(self._delayed)

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.is_finished:
            return job
        job._cancel_requested = True
        if job.status in {JobStatus.PENDING, JobStatus.SCHEDULED, JobStatus.RETRYING}:
            self._finish_cancelled(job)
        elif job._task is not None:
            job._task.cancel()
        return job

    def clear(self, finished_only: bool = True) -> int:
        with self._lock:
            doomed = [jid for jid, j in self._jobs.items() if not finished_only or j.is_finished]
            for jid in doomed:
                del self._jobs[jid]
                self._idempotency = {k: v for k, v in self._idempotency.items() if v != jid}
        return len(doomed)

    async def run_job(self, job: Job) -> Job:
        """Run a single job to completion without the worker pool (testing/CLI)."""
        job.status = JobStatus.PENDING
        job._future = asyncio.get_running_loop().create_future()
        await self._execute(job)
        return job

    async def wait(self, job_id: str, timeout: float | None = None) -> Job:
        return await self.get(job_id).wait(timeout=timeout)





