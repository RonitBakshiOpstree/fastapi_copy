"""In-process job queue for FastAPI.

A bounded, priority-aware queue with worker tasks, retries with
exponential backoff, delayed/scheduled jobs, timeouts, idempotency,
hooks, cancellation and progress reporting. Jobs run in the same
process/event loop as the app (no broker/persistence).

Quick start::

    from fastapi import FastAPI
    from fastapi.jobs import JobQueue

    queue = JobQueue(max_workers=4)
    app = FastAPI(job_queue=queue)

    @queue.job(max_attempts=3)
    async def send_email(to: str) -> None: ...

    @app.post("/notify")
    async def notify(queue: JobQueue):
        job = queue.enqueue(send_email, "a@b.c", delay=2)
        return job.to_dict()

Workers start/stop with the app lifespan automatically.
"""

from fastapi.jobs.dependencies import get_current_job, get_job_queue, resolve_job_queue
from fastapi.jobs.models import (
    Job as Job,
)
from fastapi.jobs.models import (
    JobPriority as JobPriority,
)
from fastapi.jobs.models import (
    JobQueueConfig as JobQueueConfig,
)
from fastapi.jobs.models import (
    JobQueueError as JobQueueError,
)
from fastapi.jobs.models import (
    JobNotFoundError as JobNotFoundError,
)
from fastapi.jobs.models import (
    JobStatus as JobStatus,
)
from fastapi.jobs.models import (
    QueueFullError as QueueFullError,
)
from fastapi.jobs.models import (
    QueueStats as QueueStats,
)
from fastapi.jobs.models import (
    RetryPolicy as RetryPolicy,
)
from fastapi.jobs.queue import (
    JobQueue as JobQueue,
)
from fastapi.jobs.queue import (
    RegisteredJob as RegisteredJob,
)
from fastapi.jobs.queue import (
    get_default_job_queue as get_default_job_queue,
)
from fastapi.jobs.queue import (
    set_default_job_queue as set_default_job_queue,
)

__all__ = [
    "Job",
    "JobPriority",
    "JobQueue",
    "JobQueueConfig",
    "JobQueueError",
    "JobNotFoundError",
    "JobStatus",
    "QueueFullError",
    "QueueStats",
    "RegisteredJob",
    "RetryPolicy",
    "get_current_job",
    "get_default_job_queue",
    "get_job_queue",
    "resolve_job_queue",
    "set_default_job_queue",
]
