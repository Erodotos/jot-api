FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first so code changes reuse this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md alembic.ini ./
COPY alembic ./alembic
COPY src ./src
RUN uv sync --locked --no-dev

RUN useradd --system --no-create-home jot
USER jot

EXPOSE 8000

# Migrate, then serve. Migrations are idempotent on an already-migrated database.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn jot_api.main:app --host 0.0.0.0 --port 8000"]
