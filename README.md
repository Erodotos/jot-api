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

### API contract
`CONTRACT_REF` pins the commit of `Erodotos/jot-planning` whose `docs/openapi.yaml` this API
implements. `tests/contract/test_openapi.py` compares the app's paths, methods and response
status codes with that file, read with `git show <CONTRACT_REF>:docs/openapi.yaml` from a clone at
`../jot-planning` (or `JOT_PLANNING_DIR`). Without a clone the test is skipped locally; in CI it
fails. Routes not built yet are listed in its `PENDING` set: remove a route from it when you build
it. To move to a newer contract, change `CONTRACT_REF` in its own PR. Status codes must match
exactly, and FastAPI adds a `422` to any operation with parameters or a body: where the contract
lists no `422`, the route must not advertise one.

New migration: `uv run alembic revision -m "<what>"` (add `--autogenerate` once models exist).

## Contributing
Work happens through issues labeled `ready-for-agent`. See `CLAUDE.md` for the rules agents and
people follow, and the planning repo's `ONBOARDING.md` for the whole flow.
