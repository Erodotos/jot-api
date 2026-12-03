"""GET /api/notes/{id} and PUT /api/notes/{id} (T016).

US3 scenarios 1-3, FR-018 (another user's note, a missing note and a malformed id are the same
404) and FR-019 (version is required on save but not compared until slice 3).
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.notes.models import Note

pytestmark = pytest.mark.anyio

# `client` comes from tests/conftest.py, whose app allows this origin.
HEADERS = {"Origin": "http://localhost:8080"}
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture value
NOTE_KEYS = {"id", "title", "body", "version", "created_at", "updated_at"}
UNAUTHENTICATED = {"error": {"code": "unauthenticated", "message": "Not signed in."}}
NOT_FOUND = {"error": {"code": "not_found", "message": "Note not found."}}
# Ids that can never be a visible note: not UUIDs, UUIDs in a non-canonical spelling, or nothing
# that looks like an id at all.
MALFORMED_IDS = [
    "not-a-uuid",
    "00000000-0000-0000-0000-000000000000",
    "{00000000-0000-4000-8000-000000000000}",
    "00000000000040008000000000000000",
    "123",
    "00000000-0000-0000-0000-00000000000g",
    "%00",
    "' OR 1=1 --",
    "a" * 300,
]


class Caller:
    """A signed-up user and their session token, which each request sends explicitly."""

    def __init__(self, user_id: str, token: str) -> None:
        self.id = user_id
        self.token = token

    @property
    def cookie(self) -> dict[str, str]:
        return {"Cookie": f"jot_session={self.token}"}


async def _signup(client: httpx.AsyncClient) -> Caller:
    client.cookies.clear()
    response = await client.post(
        "/api/auth/signup",
        headers=HEADERS,
        json={"email": f"ana-{uuid.uuid4().hex[:8]}@example.com", "password": PASSWORD},
    )
    assert response.status_code == 201
    token = response.cookies["jot_session"]
    client.cookies.clear()
    return Caller(response.json()["id"], token)


async def _create(client: httpx.AsyncClient, user: Caller, payload: Any) -> httpx.Response:
    client.cookies.clear()
    return await client.post("/api/notes", headers={**HEADERS, **user.cookie}, json=payload)


async def _list_ids(client: httpx.AsyncClient, user: Caller) -> list[str]:
    client.cookies.clear()
    response = await client.get("/api/notes", headers=user.cookie)
    assert response.status_code == 200
    return [item["id"] for item in response.json()["items"]]


async def _row(db_session: AsyncSession, note_id: str) -> Note:
    db_session.expire_all()  # read what the app committed, not a cached copy
    result = await db_session.execute(select(Note).where(Note.id == uuid.UUID(note_id)))
    return result.scalar_one()


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp)


async def _get(client: httpx.AsyncClient, user: Caller | None, note_id: str) -> httpx.Response:
    client.cookies.clear()
    cookie = user.cookie if user is not None else {}
    return await client.get(f"/api/notes/{note_id}", headers=cookie)


async def _put(
    client: httpx.AsyncClient, user: Caller | None, note_id: str, payload: Any
) -> httpx.Response:
    client.cookies.clear()
    cookie = user.cookie if user is not None else {}
    return await client.put(f"/api/notes/{note_id}", headers={**HEADERS, **cookie}, json=payload)


async def _create_note(
    client: httpx.AsyncClient, user: Caller, title: str = "Groceries", body: str = "- milk"
) -> dict[str, Any]:
    response = await _create(client, user, {"title": title, "body": body})
    assert response.status_code == 201, response.text
    note: dict[str, Any] = response.json()
    return note


async def _backdate(db_session: AsyncSession, note_id: str, by: timedelta) -> None:
    """Move a note's updated_at into the past, so a save's new time is clearly later."""
    await db_session.execute(
        update(Note)
        .where(Note.id == uuid.UUID(note_id))
        .values(updated_at=Note.updated_at - by, created_at=Note.created_at - by)
    )
    await db_session.commit()


# --- US3 scenario 2: open a note -------------------------------------------------------


async def test_get_returns_the_callers_note(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana, "Plans", "# Heading\n\nbody")

    response = await _get(client, ana, created["id"])

    assert response.status_code == 200
    assert set(response.json()) == NOTE_KEYS
    assert response.json() == created


async def test_get_accepts_an_upper_case_id(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana)

    response = await _get(client, ana, created["id"].upper())

    assert response.status_code == 200
    assert response.json()["id"] == created["id"]


# --- US3 scenario 1, FR-019: save ----------------------------------------------------------


async def test_save_stores_the_change_and_increments_the_version(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana)
    await _backdate(db_session, created["id"], timedelta(hours=1))
    before = await _row(db_session, created["id"])

    response = await _put(
        client, ana, created["id"], {"title": "Shopping", "body": "- eggs", "version": 1}
    )

    assert response.status_code == 200
    saved = response.json()
    assert set(saved) == NOTE_KEYS
    assert saved["id"] == created["id"]
    assert (saved["title"], saved["body"], saved["version"]) == ("Shopping", "- eggs", 2)
    assert _parse(saved["created_at"]) == before.created_at
    assert _parse(saved["updated_at"]) > before.updated_at
    row = await _row(db_session, created["id"])
    assert (row.title, row.body, row.version) == ("Shopping", "- eggs", 2)
    assert row.updated_at == _parse(saved["updated_at"])
    assert row.created_at == before.created_at
    assert str(row.owner_id) == ana.id
    assert (await _get(client, ana, created["id"])).json() == saved


async def test_each_save_adds_one_even_without_changes(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana, "Same", "same")
    same = {"title": "Same", "body": "same"}

    versions = [
        (await _put(client, ana, created["id"], {**same, "version": n})).json()["version"]
        for n in (1, 2, 3)
    ]

    assert versions == [2, 3, 4]


@pytest.mark.parametrize("sent", [1, 5, 1_000_000], ids=["stale", "ahead", "far-ahead"])
async def test_version_is_accepted_but_not_compared(client: httpx.AsyncClient, sent: int) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana)
    await _put(client, ana, created["id"], {"title": "v2", "body": "", "version": 1})

    response = await _put(client, ana, created["id"], {"title": "v3", "body": "", "version": sent})

    assert response.status_code == 200
    assert response.json()["version"] == 3  # stored version + 1, never the one sent


async def test_a_saved_note_moves_to_the_top_of_the_list(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    older = await _create_note(client, ana, "Older")
    newer = await _create_note(client, ana, "Newer")
    await _backdate(db_session, older["id"], timedelta(hours=1))

    await _put(client, ana, older["id"], {"title": "Older", "body": "edited", "version": 1})

    assert await _list_ids(client, ana) == [older["id"], newer["id"]]


async def test_save_ignores_id_owner_and_timestamps_in_the_body(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    created = await _create_note(client, ana)
    payload = {
        "title": "t",
        "body": "b",
        "version": 1,
        "id": str(uuid.uuid4()),
        "owner_id": ben.id,
        "created_at": "2000-01-01T00:00:00Z",
    }

    response = await _put(client, ana, created["id"], payload)

    assert response.status_code == 200
    assert response.json()["id"] == created["id"]
    assert response.json()["created_at"] == created["created_at"]
    assert str((await _row(db_session, created["id"])).owner_id) == ana.id


# --- Save validation: same rules as create, plus version ----------------------------------


@pytest.mark.parametrize(
    ("payload", "fields"),
    [
        ({"title": "a" * 201, "body": "", "version": 1}, {"title"}),
        ({"title": "ok", "body": "a" * 100_001, "version": 1}, {"body"}),
        ({"title": "  ", "body": "", "version": 1}, {"body"}),
        ({"title": "t", "body": "x\x00y", "version": 1}, {"body"}),
        ({"title": "t", "body": "b"}, {"version"}),
        ({"title": "t", "body": "b", "version": 0}, {"version"}),
        ({"title": "t", "body": "b", "version": -1}, {"version"}),
        ({"title": "t", "body": "b", "version": "2"}, {"version"}),
        ({"title": "t", "body": "b", "version": 1.5}, {"version"}),
        ({"title": "t", "body": "b", "version": True}, {"version"}),
        ({"title": "t", "body": "b", "version": None}, {"version"}),
        ({"body": "b", "version": 1}, {"title"}),
        ({"title": "t", "version": 1}, {"body"}),
    ],
    ids=[
        "title-201",
        "body-100001",
        "empty-note",
        "nul",
        "no-version",
        "version-0",
        "version-negative",
        "version-string",
        "version-float",
        "version-bool",
        "version-null",
        "no-title",
        "no-body",
    ],
)
async def test_invalid_save_is_422_and_changes_nothing(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    payload: dict[str, Any],
    fields: set[str],
) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana)

    response = await _put(client, ana, created["id"], payload)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == fields
    row = await _row(db_session, created["id"])
    assert (row.title, row.body, row.version) == (created["title"], created["body"], 1)


async def test_save_accepts_the_limits(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    created = await _create_note(client, ana)
    title, body = "é" * 200, "日" * 100_000

    response = await _put(client, ana, created["id"], {"title": title, "body": body, "version": 1})

    assert response.status_code == 200
    assert (response.json()["title"], response.json()["body"]) == (title, body)


# --- FR-018, US3 scenario 3: one identical 404 --------------------------------------------


async def test_another_users_note_is_404_on_get(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    note = await _create_note(client, ana)

    response = await _get(client, ben, note["id"])

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


async def test_another_users_note_is_404_on_save_and_unchanged(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    note = await _create_note(client, ana, "Ana's", "private")

    response = await _put(client, ben, note["id"], {"title": "Ben", "body": "!", "version": 1})

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    row = await _row(db_session, note["id"])
    assert (row.title, row.body, row.version, str(row.owner_id)) == ("Ana's", "private", 1, ana.id)


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_missing_foreign_and_malformed_ids_get_the_identical_404(
    client: httpx.AsyncClient, method: str
) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    foreign = (await _create_note(client, ana))["id"]
    missing = str(uuid.uuid4())
    payload = {"title": "t", "body": "b", "version": 1}

    responses = []
    for note_id in [foreign, missing, *MALFORMED_IDS]:
        if method == "GET":
            responses.append(await _get(client, ben, note_id))
        else:
            responses.append(await _put(client, ben, note_id, payload))

    for response in responses:
        assert response.status_code == 404, response.request.url
        assert response.json() == NOT_FOUND
    # Same headers too, apart from those that always differ (none set per note today).
    header_sets = {tuple(sorted(response.headers.keys())) for response in responses}
    assert len(header_sets) == 1
    assert {response.content for response in responses} == {responses[0].content}


# --- No valid session ------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_without_a_session_is_401_for_any_id(client: httpx.AsyncClient, method: str) -> None:
    ana = await _signup(client)
    note = await _create_note(client, ana)
    payload = {"title": "t", "body": "b", "version": 1}

    for note_id in [note["id"], str(uuid.uuid4()), "not-a-uuid"]:
        if method == "GET":
            response = await _get(client, None, note_id)
        else:
            response = await _put(client, None, note_id, payload)
        assert response.status_code == 401
        assert response.json() == UNAUTHENTICATED


async def test_save_from_another_origin_is_403_and_unchanged(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    note = await _create_note(client, ana)

    response = await client.put(
        f"/api/notes/{note['id']}",
        headers={"Origin": "https://evil.example.com", **ana.cookie},
        json={"title": "x", "body": "", "version": 1},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert (await _row(db_session, note["id"])).version == 1
