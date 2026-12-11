"""Job models, statuses, retry policy and configuration for the job queue.

Dependency-light (stdlib only) so it can be imported anywhere without
circular imports. In-process: jobs live in memory, same process/loop.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, IntEnum
from typing import Any, Callable

__all__ = [
    "Job",
    "JobPriority",
    "JobQueueConfig",
    "JobQueueError",
    "JobNotFoundError",
    "JobStatus",
    "QueueFullError",
    "QueueStats",
    "RetryPolicy",
    "current_job_var",
    "get_current_job",
]


class JobQueueError(RuntimeError):
    """Base error for job-queue failures."""


class QueueFullError(JobQueueError):
    """Raised when a bounded queue rejects a new job."""


class JobNotFoundError(JobQueueError, KeyError):
    """Raised when a job id is unknown to the queue."""


class JobStatus(str, Enum):
    PENDING = "pending"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_finished(self) -> bool:
        return self in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}


class JobPriority(IntEnum):
    LOW = 0
    NORMAL = 10
    HIGH = 20
    CRITICAL = 30

@dataclass
class RetryPolicy:
    """Retry behaviour for a job (exponential backoff with jitter)."""

    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 60.0
    backoff_factor: float = 2.0
    jitter: float = 0.1
    retry_on: tuple[type[BaseException], ...] | None = None

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("delays must be >= 0")

    def should_retry(self, exc: BaseException, attempts: int) -> bool:
        if attempts >= self.max_attempts:
            return False
        return self.retry_on is None or isinstance(exc, self.retry_on)

    def compute_delay(self, attempts: int) -> float:
        delay = min(self.max_delay, self.base_delay * self.backoff_factor ** max(0, attempts - 1))
        if self.jitter:
            delay += random.uniform(0, self.jitter * delay)
        return delay


@dataclass
class JobQueueConfig:
    """Configuration for :class:`~fastapi.jobs.JobQueue`."""

    max_workers: int = 4
    max_queue_size: int | None = None
    default_timeout: float | None = None
    default_max_attempts: int = 1
    default_retry_policy: RetryPolicy | None = None
    result_ttl: float | None = None
    poll_interval: float = 0.1
    queue_name: str = "default"
    shutdown_timeout: float = 30.0

    def __post_init__(self) -> None:
        if self.max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        if self.poll_interval <= 0:
            raise ValueError("poll_interval must be > 0")


@dataclass
class QueueStats:
    queue_name: str = "default"
    pending: int = 0
    scheduled: int = 0
    running: int = 0
    retrying: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0
    enqueued_total: int = 0
    retried_total: int = 0
    workers: int = 0
    workers_idle: int = 0
    paused: bool = False
    started: bool = False

    def to_dict(self) -> dict[str, Any]:
        queued = self.pending + self.scheduled + self.retrying
        total = queued + self.running + self.succeeded + self.failed + self.cancelled
        return {
            "queue_name": self.queue_name,
            "pending": self.pending, "scheduled": self.scheduled,
            "running": self.running, "retrying": self.retrying,
            "succeeded": self.succeeded, "failed": self.failed,
            "cancelled": self.cancelled, "enqueued_total": self.enqueued_total,
            "retried_total": self.retried_total, "workers": self.workers,
            "workers_idle": self.workers_idle, "paused": self.paused,
            "started": self.started, "queued": queued, "total": total,
        }

current_job_var: ContextVar[Job | None] = ContextVar("fastapi_current_job", default=None)


def get_current_job() -> Job | None:
    """Return the job running in this context (inside a job function), if any."""
    return current_job_var.get()


@dataclass(eq=False)
class Job:
    """A unit of work in the queue. Awaitable: ``job = await queue.enqueue(f)``."""

    func: Callable[..., Any] | str | None = None
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    priority: int = JobPriority.NORMAL
    status: JobStatus = JobStatus.PENDING
    queue_name: str = "default"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: float = field(default_factory=time.monotonic)
    created_at_dt: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    scheduled_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    attempts: int = 0
    max_attempts: int = 1
    retry_policy: RetryPolicy | None = None
    timeout: float | None = None
    idempotency_key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    error: str | None = None
    progress: float = 0.0
    progress_message: str | None = None
    _future: asyncio.Future[Job] | None = field(default=None, repr=False)
    _exception: BaseException | None = field(default=None, repr=False)
    _task: asyncio.Task[Any] | None = field(default=None, repr=False)
    _cancel_requested: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = getattr(self.func, "__name__", None) or str(self.func)
        if not self.scheduled_at:
            self.scheduled_at = self.created_at

    @property
    def is_finished(self) -> bool:
        return self.status.is_finished

    def done(self) -> bool:
        return self.is_finished

    def __await__(self) -> Any:
        return self.wait().__await__()

    async def wait(self, timeout: float | None = None) -> Job:
        """Wait until the job finishes. Raises the job's exception on failure."""
        if self.is_finished:
            if self._exception is not None:
                raise self._exception
            return self
        if self._future is None or (self._future.done() and not self.is_finished):
            self._future = asyncio.get_running_loop().create_future()
        if timeout is not None:
            await asyncio.wait_for(asyncio.shield(self._future), timeout=timeout)
        else:
            await self._future
        if self._exception is not None:
            raise self._exception
        return self

    def set_progress(self, progress: float, message: str | None = None) -> None:
        self.progress = max(0.0, min(1.0, float(progress)))
        if message is not None:
            self.progress_message = message

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "status": self.status.value,
            "priority": int(self.priority), "queue_name": self.queue_name,
            "created_at": self.created_at_dt.isoformat(),
            "scheduled_at": self.scheduled_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "attempts": self.attempts,
            "max_attempts": self.max_attempts, "timeout": self.timeout,
            "idempotency_key": self.idempotency_key, "metadata": self.metadata,
            "result": self.result, "error": self.error,
            "progress": self.progress, "progress_message": self.progress_message,
        }


