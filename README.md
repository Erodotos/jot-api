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
file. Register a new models module in `src/jot_api/models.py` so autogenerate sees it;
`tests/test_migrations.py` fails if migrations and models drift apart.

## Errors and the request guard
`src/jot_api/errors.py` makes every error body match the contract's
`{"error": {"code", "message", "fields"?}}`. In a route, `raise ApiError(status, code, message)`
using a code from `openapi.yaml`; request validation failures become `422 validation_failed` with
`fields` automatically. POST/PUT/PATCH/DELETE need `Content-Type: application/json` and an
`Origin` listed in `APP_ORIGINS`, otherwise `403 forbidden_origin` (ADR 0005), so tests and
clients must send both, even for requests with no body such as logout.

## Accounts and sessions
`src/jot_api/auth/` holds sign-up and the session plumbing (ADR 0005). `passwords.py` hashes with
argon2id; hashing is slow by design, so routes call it through `run_in_threadpool`. `sessions.py`
issues a 32-byte random token as the `jot_session` cookie (HttpOnly, SameSite=Lax, Path=/,
Secure per `COOKIE_SECURE`) and stores only its SHA-256 in `sessions.token_hash`; look a cookie
up with `hash_token(token)`. Emails are trimmed and lower-cased before they reach the database,
which also enforces that form. Routes read settings through `Depends(get_settings)`;
`create_app(settings)` points that dependency at the settings it is given. The database session
(`db.get_session`) still uses the environment's `DATABASE_URL`, so tests override `get_session`
too (see `tests/integration/test_signup.py`).

## Contributing
Work happens through issues labeled `ready-for-agent`. See `CLAUDE.md` for the rules agents and
people follow, and the planning repo's `ONBOARDING.md` for the whole flow.
