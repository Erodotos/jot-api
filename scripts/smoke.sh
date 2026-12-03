#!/usr/bin/env bash
# Compose smoke test: run against a stack started with `docker compose up -d --build`.
# Walks the main flow through the web origin, restarts the stack, then checks that the data
# survived and that the API did not run a migration again (US4, FR-020, SC-005).
#
# Usage: scripts/smoke.sh        (from the repo root; needs curl, jq and docker compose)
# Env:   BASE_URL (default http://localhost:8080), READY_TIMEOUT seconds (default 120)
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8080}"
READY_TIMEOUT="${READY_TIMEOUT:-120}"
ORIGIN="http://localhost:8080"

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT
JAR="$WORK_DIR/jar"
OLD_JAR="$WORK_DIR/old-jar"
BODY="$WORK_DIR/body"

EMAIL="smoke-$(date +%s)-$RANDOM@example.com"
PASSWORD="smoke-password-$RANDOM"

fail() {
  echo "SMOKE FAIL: $*" >&2
  exit 1
}

# call METHOD PATH JAR [JSON_BODY]: sets STATUS, response body in $BODY.
# Writes always carry Origin and Content-Type (the contract's CSRF rule, ADR 0005).
call() {
  local method="$1" path="$2" jar="$3" data="${4-}"
  local args=(-sS -o "$BODY" -w '%{http_code}' -X "$method" -b "$jar" -c "$jar")
  case "$method" in
    POST | PUT | PATCH | DELETE)
      args+=(-H "Origin: $ORIGIN" -H "Content-Type: application/json" --data "${data:-{\}}")
      ;;
  esac
  STATUS="$(curl "${args[@]}" "$BASE_URL$path")" || fail "$method $path: curl failed"
}

# expect STATUS_WANTED DESCRIPTION: checks the last call.
expect() {
  [ "$STATUS" = "$1" ] || fail "$2: expected HTTP $1, got $STATUS ($(head -c 300 "$BODY"))"
}

# expect_json JQ_FILTER WANTED DESCRIPTION: checks a field of the last response.
expect_json() {
  local got
  got="$(jq -r "$1" "$BODY")" || fail "$3: response is not JSON ($(head -c 300 "$BODY"))"
  [ "$got" = "$2" ] || fail "$3: expected $1 = $2, got $got"
}

migrations_run() {
  # Count Alembic upgrade lines in the API log (one per applied migration).
  docker compose logs --no-color api 2>&1 | grep -c 'Running upgrade' || true
}

echo "Waiting for $BASE_URL (up to ${READY_TIMEOUT}s)..."
wait_ready() {
  local deadline=$((SECONDS + READY_TIMEOUT))
  until [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE_URL/api/me" || true)" = "401" ]; do
    [ "$SECONDS" -lt "$deadline" ] || fail "stack not ready after ${READY_TIMEOUT}s (GET /api/me never returned 401)"
    sleep 2
  done
}
wait_ready

MIGRATIONS_BEFORE="$(migrations_run)"
[ "$MIGRATIONS_BEFORE" -ge 1 ] || fail "expected the API log to show the first migration, found none"

echo "Sign up $EMAIL"
call POST /api/auth/signup "$JAR" "{\"email\":\"$EMAIL\",\"password\":\"$PASSWORD\"}"
expect 201 "signup"
grep -q jot_session "$JAR" || fail "signup did not set the jot_session cookie"

echo "Create and edit a note"
call POST /api/notes "$JAR" '{"title":"Smoke","body":"first"}'
expect 201 "create note"
expect_json .version 1 "create note"
NOTE_ID="$(jq -r .id "$BODY")"
[ -n "$NOTE_ID" ] && [ "$NOTE_ID" != "null" ] || fail "create note: no id in response"

call PUT "/api/notes/$NOTE_ID" "$JAR" '{"title":"Smoke","body":"second","version":1}'
expect 200 "update note"
expect_json .version 2 "update note"

echo "List notes and GET /api/me"
call GET /api/notes "$JAR"
expect 200 "list notes"
expect_json "[.items[] | select(.id == \"$NOTE_ID\")] | length" 1 "list notes"
call GET /api/me "$JAR"
expect 200 "me"
expect_json .email "$EMAIL" "me"

echo "Log out; the old cookie must stop working"
cp "$JAR" "$OLD_JAR"
call POST /api/auth/logout "$JAR"
expect 204 "logout"
call GET /api/me "$OLD_JAR"
expect 401 "old cookie after logout"

echo "Restart the stack"
docker compose restart
wait_ready

echo "Log in again; the note must still be there at version 2"
call POST /api/auth/login "$JAR" "{\"email\":\"$EMAIL\",\"password\":\"$PASSWORD\"}"
expect 200 "login after restart"
call GET "/api/notes/$NOTE_ID" "$JAR"
expect 200 "get note after restart"
expect_json .version 2 "note after restart"
expect_json .body second "note after restart"

MIGRATIONS_AFTER="$(migrations_run)"
[ "$MIGRATIONS_AFTER" = "$MIGRATIONS_BEFORE" ] ||
  fail "a migration ran again on restart ($MIGRATIONS_BEFORE -> $MIGRATIONS_AFTER 'Running upgrade' log lines)"

echo "SMOKE OK"
