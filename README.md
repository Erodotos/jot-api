# jot-api

Part of jot. Product description, specs, API contract and decisions live in
[jot-planning](https://github.com/Erodotos/jot-planning).

## Develop
```bash
cp .env.example .env   # then fill in development values
make install
make run
make test
```

### Local database
The API and its tests need Postgres 16 (no SQLite, ADR 0004). A throwaway container matching
`.env.example` (dev-only credentials):
```bash
docker run -d --name jot-db -p 5432:5432 \
  -e POSTGRES_USER=jot -e POSTGRES_PASSWORD=jot -e POSTGRES_DB=jot postgres:16-alpine
uv run alembic upgrade head   # apply migrations to DATABASE_URL
```
`make test` does not touch the `DATABASE_URL` database's contents: each test run creates a fresh
`jot_test_<random>` database on the same server, migrates it to head and drops it afterwards.

New migration: `uv run alembic revision --autogenerate -m "<what>"`, then review the generated
file. A new models module must be imported in `alembic/env.py` (and `tests/test_migrations.py`)
so autogenerate sees it; `tests/test_migrations.py` fails if migrations and models drift apart.

## Contributing
Work happens through issues labeled `ready-for-agent`. See `CLAUDE.md` for the rules agents and
people follow, and the planning repo's `ONBOARDING.md` for the whole flow.
