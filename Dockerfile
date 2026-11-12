# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS base

COPY --from=uv /uv /uvx /usr/local/bin/
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy
RUN groupadd --gid 1000 app && useradd --uid 1000 --gid app --create-home app

# Source is mounted by Compose. Dependencies live outside the workspace so a
# host .venv is never reused inside the development container.
FROM base AS development
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git openssh-client postgresql-client \
    && rm -rf /var/lib/apt/lists/*
ENV UV_PROJECT_ENVIRONMENT=/home/app/.venv \
    PATH="/home/app/.venv/bin:$PATH"
WORKDIR /workspaces/DecisionFlow
RUN chown app:app /workspaces/DecisionFlow
USER app
CMD ["sleep", "infinity"]

FROM base AS builder
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ ./src/
RUN uv sync --locked --no-dev --no-editable

FROM base AS runtime
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
USER app
# Stage 3 will supply the API entrypoint; this stage only validates packaging.
CMD ["python", "--version"]
