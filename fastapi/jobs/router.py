"""Optional HTTP endpoints for inspecting/controlling the job queue.

Mount with ``app.include_router(job_router)`` (also doable by hand).
Requires injecting the queue: ``from fastapi.jobs.router import job_router``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.jobs.dependencies import get_job_queue
from fastapi.jobs.models import JobNotFoundError, JobStatus
from fastapi.jobs.queue import JobQueue

__all__ = ["job_router"]


def _queue(request: Request) -> JobQueue:
    return get_job_queue(request)


def _get_or_404(queue: JobQueue, job_id: str) -> Any:
    try:
        return queue.get(job_id).to_dict()
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found") from None


def create_job_router(*, prefix: str = "/jobs", tags: list[str] | None = None) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=tags or ["jobs"])

    @router.get("/stats")
    async def queue_stats(queue: JobQueue = Depends(_queue)) -> dict[str, Any]:
        return queue.stats().to_dict()

    @router.get("")
    async def list_jobs(
        status: JobStatus | None = None,
        name: str | None = None,
        queue: JobQueue = Depends(_queue),
    ) -> list[dict[str, Any]]:
        return [job.to_dict() for job in queue.list(status=status, name=name)]

    @router.get("/{job_id}")
    async def get_job(job_id: str, queue: JobQueue = Depends(_queue)) -> dict[str, Any]:
        return _get_or_404(queue, job_id)

    @router.post("/{job_id}/cancel")
    async def cancel_job(job_id: str, queue: JobQueue = Depends(_queue)) -> dict[str, Any]:
        try:
            return queue.cancel(job_id).to_dict()
        except JobNotFoundError:
            raise HTTPException(status_code=404, detail="Job not found") from None

    @router.post("/pause")
    async def pause_queue(queue: JobQueue = Depends(_queue)) -> dict[str, Any]:
        queue.pause()
        return queue.stats().to_dict()

    @router.post("/resume")
    async def resume_queue(queue: JobQueue = Depends(_queue)) -> dict[str, Any]:
        queue.resume()
        return queue.stats().to_dict()

    @router.delete("", status_code=200)
    async def clear_jobs(
        finished_only: bool = Query(True),
        queue: JobQueue = Depends(_queue),
    ) -> dict[str, Any]:
        return {"cleared": queue.clear(finished_only=finished_only)}

    return router


job_router = create_job_router()
