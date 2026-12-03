"""POST /api/notes and GET /api/notes (T013).

US2 scenarios 1, 4 and 5, FR-011-FR-013, the title and body limits from data-model.md, and
that one user's notes never reach another (US3 scenario 3, for listing).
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
SUMMARY_KEYS = {"id", "title", "version", "updated_at"}
UNAUTHENTICATED = {"error": {"code": "unauthenticated", "message": "Not signed in."}}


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


async def _create(client: httpx.AsyncClient, user: Caller | None, payload: Any) -> httpx.Response:
    client.cookies.clear()
    cookie = user.cookie if user is not None else {}
    return await client.post("/api/notes", headers={**HEADERS, **cookie}, json=payload)


async def _create_ok(client: httpx.AsyncClient, user: Caller, title: str, body: str = "") -> str:
    response = await _create(client, user, {"title": title, "body": body})
    assert response.status_code == 201, response.text
    note_id: str = response.json()["id"]
    return note_id


async def _list(client: httpx.AsyncClient, user: Caller | None) -> httpx.Response:
    client.cookies.clear()
    return await client.get("/api/notes", headers=user.cookie if user is not None else {})


async def _list_ids(client: httpx.AsyncClient, user: Caller) -> list[str]:
    response = await _list(client, user)
    assert response.status_code == 200
    return [item["id"] for item in response.json()["items"]]


async def _set_updated_at(db_session: AsyncSession, note_id: str, when: datetime) -> None:
    await db_session.execute(
        update(Note).where(Note.id == uuid.UUID(note_id)).values(updated_at=when)
    )
    await db_session.commit()


async def _row(db_session: AsyncSession, note_id: str) -> Note:
    db_session.expire_all()  # read what the app committed, not a cached copy
    result = await db_session.execute(select(Note).where(Note.id == uuid.UUID(note_id)))
    return result.scalar_one()


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp)


# --- FR-011, FR-012, US2 scenario 1: create -------------------------------------------------


async def test_create_returns_the_note_at_version_1(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)

    response = await _create(client, ana, {"title": "Groceries", "body": "- milk\n- *eggs*"})

    assert response.status_code == 201
    note = response.json()
    assert set(note) == NOTE_KEYS
    assert uuid.UUID(note["id"]).version == 4
    assert note["title"] == "Groceries"
    assert note["body"] == "- milk\n- *eggs*"
    assert note["version"] == 1
    created_at, updated_at = _parse(note["created_at"]), _parse(note["updated_at"])
    assert created_at.utcoffset() == timedelta(0)
    assert updated_at == created_at

    row = await _row(db_session, note["id"])
    assert str(row.owner_id) == ana.id
    assert (row.title, row.body, row.version) == ("Groceries", "- milk\n- *eggs*", 1)
    assert (row.created_at, row.updated_at) == (created_at, updated_at)


async def test_a_new_note_appears_at_the_top_of_the_list(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    older = await _create_ok(client, ana, "Older")

    newer = await _create_ok(client, ana, "Newer")

    assert await _list_ids(client, ana) == [newer, older]


@pytest.mark.parametrize(
    ("title", "body"),
    [("Only a title", ""), ("", "Only a body"), ("   ", "Blank title, real body"), ("", " ")],
    ids=["title-only", "body-only", "blank-title", "whitespace-body"],
)
async def test_a_note_needs_only_a_title_or_a_body(
    client: httpx.AsyncClient, title: str, body: str
) -> None:
    ana = await _signup(client)

    response = await _create(client, ana, {"title": title, "body": body})

    assert response.status_code == 201
    # Stored as sent: the title is trimmed only to decide whether the note is empty.
    assert (response.json()["title"], response.json()["body"]) == (title, body)


@pytest.mark.parametrize("title", ["", "   ", "\t\n "], ids=["empty", "spaces", "whitespace"])
async def test_an_empty_note_is_422_and_not_stored(client: httpx.AsyncClient, title: str) -> None:
    ana = await _signup(client)

    response = await _create(client, ana, {"title": title, "body": ""})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == {"body"}
    assert await _list_ids(client, ana) == []


async def test_client_cannot_choose_owner_id_or_version(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    chosen_id = str(uuid.uuid4())

    response = await _create(
        client,
        ana,
        {"title": "Mine", "body": "", "owner_id": ben.id, "version": 7, "id": chosen_id},
    )

    assert response.status_code == 201
    note = response.json()
    assert note["version"] == 1
    assert note["id"] != chosen_id
    assert str((await _row(db_session, note["id"])).owner_id) == ana.id
    assert await _list_ids(client, ben) == []


# --- Field limits (data-model.md notes.title, notes.body) ---------------------------------


async def test_title_of_200_and_body_of_100000_chars_are_accepted(
    client: httpx.AsyncClient,
) -> None:
    ana = await _signup(client)
    # Multi-byte characters: the limits count characters, not bytes.
    title, body = "é" * 200, "日" * 100_000

    response = await _create(client, ana, {"title": title, "body": body})

    assert response.status_code == 201
    assert (response.json()["title"], response.json()["body"]) == (title, body)


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"title": "a" * 201, "body": ""}, "title"),
        ({"title": "ok", "body": "a" * 100_001}, "body"),
    ],
    ids=["title-201", "body-100001"],
)
async def test_too_long_title_or_body_is_422(
    client: httpx.AsyncClient, payload: dict[str, str], field: str
) -> None:
    ana = await _signup(client)

    response = await _create(client, ana, payload)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == {field}
    assert await _list_ids(client, ana) == []


@pytest.mark.parametrize(
    ("payload", "fields"),
    [
        ({"body": "no title"}, {"title"}),
        ({"title": "no body"}, {"body"}),
        ({}, {"title", "body"}),
        ({"title": 5, "body": "x"}, {"title"}),
        ({"title": "x", "body": None}, {"body"}),
        (["not", "an", "object"], {"body"}),
    ],
    ids=["no-title", "no-body", "empty-object", "number-title", "null-body", "array"],
)
async def test_malformed_create_body_is_422(
    client: httpx.AsyncClient, payload: Any, fields: set[str]
) -> None:
    ana = await _signup(client)

    response = await _create(client, ana, payload)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == fields


@pytest.mark.parametrize("field", ["title", "body"])
async def test_nul_character_is_422_not_a_server_error(
    client: httpx.AsyncClient, field: str
) -> None:
    """Postgres text cannot hold U+0000, so it is refused as invalid input."""
    ana = await _signup(client)
    payload = {"title": "t", "body": "b", field: "before\x00after"}

    response = await _create(client, ana, payload)

    assert response.status_code == 422
    assert set(response.json()["error"]["fields"]) == {field}


# --- FR-013, US2 scenarios 4-5: list ----------------------------------------------------


async def test_new_user_gets_an_empty_list(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)

    response = await _list(client, ana)

    assert response.status_code == 200
    assert response.json() == {"items": []}


async def test_list_items_are_note_summaries(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    created = (await _create(client, ana, {"title": "Plans", "body": "secret body"})).json()

    response = await _list(client, ana)

    assert response.json() == {
        "items": [
            {
                "id": created["id"],
                "title": "Plans",
                "version": 1,
                "updated_at": created["updated_at"],
            }
        ]
    }
    assert set(response.json()["items"][0]) == SUMMARY_KEYS


async def test_list_is_newest_edit_first_then_id_desc(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    ana = await _signup(client)
    ids = [await _create_ok(client, ana, f"Note {n}") for n in range(5)]
    base = (await _row(db_session, ids[0])).updated_at
    # Edit times unrelated to creation order, with a tie that only id can break.
    edited = {
        ids[0]: base + timedelta(hours=3),
        ids[1]: base + timedelta(hours=1),
        ids[2]: base + timedelta(hours=2),
        ids[3]: base + timedelta(hours=2),
        ids[4]: base - timedelta(days=1),
    }
    for note_id, when in edited.items():
        await _set_updated_at(db_session, note_id, when)

    listed = await _list_ids(client, ana)

    tie = sorted([ids[2], ids[3]], key=uuid.UUID, reverse=True)
    assert listed == [ids[0], *tie, ids[1], ids[4]]
    response = await _list(client, ana)
    times = [_parse(item["updated_at"]) for item in response.json()["items"]]
    assert times == sorted(times, reverse=True)


# --- Ownership: another user's notes never appear ------------------------------------------


async def test_another_users_notes_never_appear_in_the_list(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)
    ben = await _signup(client)
    ana_notes = {await _create_ok(client, ana, f"Ana {n}") for n in range(3)}

    assert await _list_ids(client, ben) == []

    ben_note = await _create_ok(client, ben, "Ben's")
    assert await _list_ids(client, ben) == [ben_note]
    assert set(await _list_ids(client, ana)) == ana_notes


# --- No valid session ------------------------------------------------------------------


async def test_list_without_a_session_is_401(client: httpx.AsyncClient) -> None:
    response = await _list(client, None)

    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED


async def test_create_without_a_session_is_401_and_stores_nothing(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    title = f"orphan-{uuid.uuid4().hex}"

    response = await _create(client, None, {"title": title, "body": ""})

    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED
    found = await db_session.execute(select(Note).where(Note.title == title))
    assert found.first() is None


async def test_create_with_an_expired_or_unknown_session_is_401(
    client: httpx.AsyncClient,
) -> None:
    stranger = Caller(str(uuid.uuid4()), "not-a-real-token")

    assert (await _create(client, stranger, {"title": "x", "body": ""})).status_code == 401
    assert (await _list(client, stranger)).status_code == 401


async def test_create_from_another_origin_is_403(client: httpx.AsyncClient) -> None:
    ana = await _signup(client)

    response = await client.post(
        "/api/notes",
        headers={"Origin": "https://evil.example.com", **ana.cookie},
        json={"title": "x", "body": ""},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert await _list_ids(client, ana) == []
