# syntax=docker/dockerfile:1

# --- Build stage: resolve the locked dependencies into a virtualenv with uv ---
FROM python:3.12.16-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# Compile .pyc at build time (faster start); copy files instead of hard-linking from the
# cache mount; use the image's Python, never download one.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer is rebuilt only when the lock file changes.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

# --- Runtime stage: Python and the virtualenv only, no uv, non-root ---
FROM python:3.12.16-slim
RUN groupadd --system app && useradd --system --gid app --uid 10001 app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER app
EXPOSE 8087
# topology.yaml is bind-mounted (see docker-compose.yml), not baked in, so the graph
# can be edited without a rebuild.
# Exec form: uvicorn is PID 1 and receives SIGTERM directly for a graceful shutdown.
# --limit-concurrency 4: uvicorn answers 503 once 4 connections are open (idle
# keep-alive ones included), so at most 3 calls run at once. Eight concurrent large
# calls took the container to its 96 MiB limit; a client retries a 503 instead.
CMD ["uvicorn", "--factory", "mcp_observability.server:create_app", "--host", "0.0.0.0", "--port", "8087", "--no-access-log", "--limit-concurrency", "4"]
