# AGENTS.md

## Overview
FastAPI is a modern, high-performance Python web framework for building APIs based on standard Python type hints. It leverages Starlette for ASGI server capabilities and Pydantic for data validation, providing automatic OpenAPI documentation, editor support, and dependency injection.

## Folder map
- `.github/workflows/` - CI/CD pipelines (tests, agent docs updates via `agentmd_update.yml`)
- `generate.py` - Script that updates AGENTS.md (uses `commit_doc` function)
- `docs/en/docs/` - English documentation (MkDocs/Material theme)
  - `tutorial/` - Step-by-step user guide
  - `advanced/` - Additional features and configurations
  - `deployment/` - Deployment guides (Docker, cloud, manual, FastAPI Cloud)
  - `how-to/` - Independent recipes for specific tasks
  - `reference/` - API reference documentation
  - `security/` - Authentication/authorization guides
  - `img/`, `js/`, `css/` - Static assets
- `docs/de/docs/` - German translation of documentation
- `docs/en/data/` - YAML data files for sponsors, contributors, translators
- `fastapi/jobs/` - In-process job queue system
  - `models.py` - Job, JobStatus, JobPriority, RetryPolicy, JobQueueConfig, QueueStats, RegisteredJob
  - `queue.py` - JobQueue implementation with priority queue, worker management
  - `dependencies.py` - Dependency injection for JobQueue (`get_job_queue`, `get_current_job`)
  - `router.py` - Admin/monitoring endpoints for job queue
  - `__init__.py` - Public exports
- Root config files: `.python-version`, `.pre-commit-config.yaml`, `.gitignore`, `LICENSE`, `CITATION.cff`

## How to run
- **Install**: Uses `uv` for package management. Install dependencies with `uv sync` or `pip install -e .`
- **Dev server**: `uv run fastapi dev` (auto-reload, watches for changes)
- **Production**: `uv run fastapi run` 
- **Tests**: Not directly visible, but CI runs via GitHub Actions (`.github/workflows/test.yml` referenced in README)
- **Docs locally**: Likely `mkdocs serve` from `docs/en/` (Material for MkDocs)

## Architecture
- **Core**: FastAPI class (`fastapi/`) extends Starlette's Router, adds OpenAPI schema generation, dependency injection, request/response validation via Pydantic
- **Dependency Injection**: Custom system using `Depends()` - functions/classes declared as parameters, resolved at runtime with automatic sub-dependency resolution
- **Routing**: Path operations use decorators (`@app.get()`, `@app.post()`) with type-annotated parameters for path, query, header, cookie, body, form, file
- **OpenAPI**: Automatic schema generation from type hints, serves Swagger UI (`/docs`) and ReDoc (`/redoc`)
- **Async**: Native async/await support via Starlette, runs on any ASGI server (uvicorn, hypercorn)
- **Job Queue** (`fastapi/jobs/`): In-process background job system with priority queue, configurable workers, retry policies, and dependency injection via `JobQueue` type annotation. Jobs are async functions registered via `@job_queue.register()` or `JobQueue.add_job()`. Admin endpoints available via `JobQueue.router`.

## Conventions
- **Python version**: 3.10+ (per `.python-version` and pyproject.toml)
- **Type hints**: Heavy use of `Annotated`, `TypeVar`, generics, `Union`/`|`
- **Dependencies**: Declare as parameters with `Depends()`, support `yield` for cleanup (context managers)
- **Response models**: Use `response_model` parameter for serialization/validation/docs
- **Naming**: snake_case for functions/variables, PascalCase for classes/models
- **Documentation**: MkDocs with Material theme, bilingual (en/de), code blocks are tested Python files (`docs_src/`)
- **Job Queue**: Inject `JobQueue` via type annotation in dependencies or path operations; use `get_job_queue()` and `get_current_job()` for programmatic access; jobs are async functions returning `Any`; configure via `JobQueueConfig` (workers, max_size, default_retry_policy).

## Gotchas
- **Pydantic v2 required**: FastAPI 0.95.1+ needs Pydantic v2; migration guide in `how-to/migrate-from-pydantic-v1-to-pydantic-v2.md`
- **Annotated syntax**: Required for complex parameter metadata since 0.95.0
- **Dependency injection**: Dependencies run in declaration order; sub-dependencies resolved recursively
- **Async vs sync**: Path operations can be async or sync; mixing requires understanding event loop blocking
- **Body parameters**: Only one body parameter allowed per path operation (use Pydantic models for multiple fields)
- **Deployment**: Requires ASGI server (uvicorn); `fastapi run` uses uvicorn with workers for production
- **Translations**: German docs in `docs/de/` mirror English structure; keep both in sync
- **Job Queue**: In-process only (not distributed); jobs run in the same process as the API; worker count defaults to CPU count; queue is not persistent across restarts; `JobQueue` must be started via lifespan or manually with `await job_queue.start()`; shutting down waits for running jobs by default.
