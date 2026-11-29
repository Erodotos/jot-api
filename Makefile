# The command contract every repo meets, whatever the stack.
# CI runs: make install lint test

.PHONY: install test lint run build

install:
	uv sync --locked

test:
	uv run pytest

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy src tests

run:
	uv run uvicorn jot_api.main:app --reload --port 8000

build:
	@true  # not applicable yet: the container image is built by compose (slice 1 tasks)
