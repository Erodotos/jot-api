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

## Run the whole stack
`compose.yaml` starts Postgres 16 (`db`), this API (`api`, migrated on start) and the web app
(`web`). Clone the repos side by side:
```
jot/
  jot-api/    # this repo
  jot-web/    # https://github.com/Erodotos/jot-web
```
```bash
cd jot-api
docker compose up --build    # then open http://localhost:8080
docker compose down          # add -v to also drop the database volume (db-data)
```
- The image's start command runs `alembic upgrade head` and then uvicorn, so restarts on an
  already-migrated database are fine.
- `web` builds from `../jot-web`; set `JOT_WEB_DIR=/path/to/jot-web` if it lives elsewhere.
- The web container serves the SPA on :8080 and proxies `/api/` to `api:8000`. The API is not
  published to the host, and neither is Postgres (so it never clashes with a local one on 5432).
- `scripts/smoke.sh` checks a running stack end to end (sign up, notes, logout, restart, data
  and migrations). CI runs it in the `check` job; locally run `docker compose up -d --build`
  first (needs `curl` and `jq`).
- Dev-only defaults (`jot`/`jot` database credentials, `APP_ORIGINS=http://localhost:8080`,
  `COOKIE_SECURE=false` for plain HTTP) live in `compose.yaml`; `POSTGRES_USER`,
  `POSTGRES_PASSWORD`, `POSTGRES_DB` and `APP_ORIGINS` can be overridden from `.env`.
  No secrets are committed.

## API contract
`CONTRACT_REF` pins the commit of `Erodotos/jot-planning` whose `docs/openapi.yaml` this API
implements. `tests/contract/test_openapi.py` compares the app's paths, methods and response
status codes with that file, read with `git show <CONTRACT_REF>:docs/openapi.yaml` from a clone at
`../jot-planning` (or `JOT_PLANNING_DIR`). Without a clone the test is skipped locally; in CI it
fails. Every contract operation must be served: there is no allow-list of unbuilt routes. To move to a newer contract, change `CONTRACT_REF` in its own PR. Status codes must match
exactly, and FastAPI adds a `422` to any operation with parameters or a body: where the contract
lists no `422`, the route must not advertise one.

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
up with `hash_token(token)`. Protected routes take `CallerSession` (`deps.py`), which accepts a
cookie only for a session that is not revoked, used in the last 7 days and created in the last
30, updates its `last_used_at`, and otherwise answers `401 unauthenticated`. Validity is judged
at `deps.utc_now`, a dependency tests override to move the clock (`clock` fixture). Emails are trimmed and lower-cased before they reach the database,
which also enforces that form. Routes read settings through `Depends(get_settings)`;
`create_app(settings)` points that dependency at the settings it is given. The database session
(`db.get_session`) still uses the environment's `DATABASE_URL`, so tests override `get_session`
too (see `tests/integration/test_signup.py`).

## Notes
`src/jot_api/notes/` holds the `notes` table and `/api/notes`. Every notes route takes
`CallerSession`, and every query filters on `owner_id` = the caller's user: never load a note by
id alone. The list is ordered `updated_at desc, id desc`, served by the
`(owner_id, updated_at desc)` index. The API checks the data-model.md limits (title at most 200
characters, body at most 100,000), and the database also enforces them, along with
`version >= 1`. A note whose trimmed title and body are both empty is refused with
`422 validation_failed`, reported under the `body` field. The title is stored as sent. Text
containing U+0000 is refused with `422`, because Postgres `text` cannot store it.

## Contributing
Work happens through issues labeled `ready-for-agent`. See `CLAUDE.md` for the rules agents and
people follow, and the planning repo's `ONBOARDING.md` for the whole flow.
