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

## Conventions
- **Python version**: 3.10+ (per `.python-version` and pyproject.toml)
- **Type hints**: Heavy use of `Annotated`, `TypeVar`, generics, `Union`/`|`
- **Dependencies**: Declare as parameters with `Depends()`, support `yield` for cleanup (context managers)
- **Response models**: Use `response_model` parameter for serialization/validation/docs
- **Naming**: snake_case for functions/variables, PascalCase for classes/models
- **Documentation**: MkDocs with Material theme, bilingual (en/de), code blocks are tested Python files (`docs_src/`)

## Gotchas
- **Pydantic v2 required**: FastAPI 0.95.1+ needs Pydantic v2; migration guide in `how-to/migrate-from-pydantic-v1-to-pydantic-v2.md`
- **Annotated syntax**: Required for complex parameter metadata since 0.95.0
- **Dependency injection**: Dependencies run in declaration order; sub-dependencies resolved recursively
- **Async vs sync**: Path operations can be async or sync; mixing requires understanding event loop blocking
- **Body parameters**: Only one body parameter allowed per path operation (use Pydantic models for multiple fields)
- **Deployment**: Requires ASGI server (uvicorn); `fastapi run` uses uvicorn with workers for production
- **Translations**: German docs in `docs/de/` mirror English structure; keep both in sync
