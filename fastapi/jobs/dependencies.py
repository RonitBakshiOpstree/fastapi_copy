"""Dependency helpers for the job queue.

Two ways to get the queue inside a *path operation*:

1. Annotate a parameter with ``JobQueue`` directly (resolved by FastAPI,
   like ``BackgroundTasks``)::

       from fastapi import FastAPI
       from fastapi.jobs import JobQueue

       app = FastAPI()

       @app.post("/jobs")
       async def create(queue: JobQueue):
           return queue.enqueue(process, payload).to_dict()

2. Use ``Depends(get_job_queue)``::

       from fastapi import Depends
       from fastapi.jobs import get_job_queue
       queue: JobQueue = Depends(get_job_queue)
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request

from fastapi.jobs.models import JobQueueError, get_current_job
from fastapi.jobs.queue import JobQueue, get_default_job_queue

__all__ = ["get_current_job", "get_job_queue", "resolve_job_queue"]


def resolve_job_queue(request: Any = None) -> JobQueue:
    """Resolve the queue bound to the app handling ``request``.

    Falls back to the most recently created app's queue, then to a lazily
    created process-wide default queue.
    """
    if request is not None:
        scope = getattr(request, "scope", None) or {}
        app = scope.get("app")
        queue = getattr(app, "job_queue", None)
        if queue is None:
            state = getattr(app, "state", None)
            queue = getattr(state, "job_queue", None)
        if queue is not None:
            return queue  # type: ignore[return-value]
    queue = get_default_job_queue()
    if queue is None:
        raise JobQueueError(
            "No job queue is bound to this application. "
            "Pass job_queue=JobQueue(...) (or a JobQueueConfig/dict) to "
            "FastAPI(...), or create one with get_default_job_queue()."
        )
    return queue


def get_job_queue(request: Request) -> JobQueue:
    """FastAPI dependency returning the application's :class:`JobQueue`."""
    return resolve_job_queue(request)
