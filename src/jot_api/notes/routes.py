"""`/api/notes` routes (openapi.yaml in the planning repo).

Every route depends on the caller's session, and every query is scoped to
`owner_id = <the session's user>`: a note is never loaded by id alone. A note the caller cannot
see, a missing note and a malformed id all get the same `404 not_found` (FR-018).
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Request
from pydantic import AfterValidator, BaseModel, Field, StrictInt, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.deps import CallerSession
from jot_api.db import get_session
from jot_api.errors import ApiError
from jot_api.notes.models import BODY_MAX, TITLE_MAX, Note

router = APIRouter(prefix="/api/notes", tags=["notes"])

DbSession = Annotated[AsyncSession, Depends(get_session)]

EMPTY_NOTE = "A note needs a title or a body."
NUL_CHARACTER = "Text cannot contain the NUL character."


def _no_nul(value: str) -> str:
    # Postgres text cannot store U+0000; refuse it here rather than fail on insert.
    if "\x00" in value:
        raise PydanticCustomError("value_error", NUL_CHARACTER)
    return value


class NoteCreate(BaseModel):
    """`NoteCreate`. Unknown fields (owner_id, version, id, ...) are ignored."""

    title: Annotated[str, Field(max_length=TITLE_MAX), AfterValidator(_no_nul)]
    body: Annotated[str, Field(max_length=BODY_MAX), AfterValidator(_no_nul)]

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        # data-model.md: a note with both title and body empty (after trimming the title) is
        # refused. The title is stored as sent; trimming only decides emptiness. A whole-model
        # error has no field of its own, so the error handler reports it under `body` (the
        # request body).
        if not self.title.strip() and not self.body:
            raise PydanticCustomError("value_error", EMPTY_NOTE)
        return self


class NoteUpdate(NoteCreate):
    """`NoteUpdate`: NoteCreate plus the version the edit was based on.

    `version` is required (a JSON integer >= 1) but not compared with the stored one until
    slice 3 (FR-019); the saved note's version is always the stored version + 1.
    """

    version: Annotated[StrictInt, Field(ge=1)]


class NoteSummaryOut(BaseModel):
    id: uuid.UUID
    title: str
    version: int
    updated_at: datetime


class NoteOut(NoteSummaryOut):
    body: str
    created_at: datetime


class NoteListOut(BaseModel):
    items: list[NoteSummaryOut]


_UNAUTHENTICATED: dict[int | str, dict[str, Any]] = {401: {"description": "unauthenticated."}}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"description": "Note does not exist or is not visible to this user."}
}


def _note_not_found() -> ApiError:
    return ApiError(404, "not_found", "Note not found.")


# Notes get random (v4) ids and clients cannot choose one, so no note ever has the nil UUID.
_NO_NOTE = uuid.UUID(int=0)


def _path_note_id(request: Request) -> uuid.UUID:
    """The `{id}` path segment as a UUID; `_NO_NOTE` when it cannot be a note's id.

    Read from the request rather than declared as a path parameter, so FastAPI neither answers
    a malformed id with its own 422 nor documents one: the contract's `NoteId` is any string,
    and an id that is not a visible note's UUID is 404 like any other unseen note. A malformed
    id still runs the same scoped query (matching nothing) rather than returning early, so its
    404 takes the same path as a missing or foreign note's. Only the canonical spelling counts
    (hyphenated, either case), so one note has one URL.
    """
    raw = str(request.path_params.get("id", ""))
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return _NO_NOTE
    return parsed if str(parsed) == raw.lower() else _NO_NOTE


PathNoteId = Annotated[uuid.UUID, Depends(_path_note_id)]
# The contract's `NoteId` parameter, documented by hand since the route does not declare it.
_NOTE_ID_PARAMETER: dict[str, Any] = {
    "parameters": [
        {
            "name": "id",
            "in": "path",
            "required": True,
            "description": "Any string; ids that are not a visible note's UUID return 404.",
            "schema": {"type": "string"},
        }
    ]
}


def _note_out(note: Note) -> NoteOut:
    return NoteOut(
        id=note.id,
        title=note.title,
        body=note.body,
        version=note.version,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


@router.get("", response_model=NoteListOut, responses=_UNAUTHENTICATED)
async def list_notes(caller: CallerSession, db: DbSession) -> NoteListOut:
    """The caller's own notes, newest edit first, then id desc (FR-013). No paging in slice 1."""
    result = await db.execute(
        select(Note.id, Note.title, Note.version, Note.updated_at)
        .where(Note.owner_id == caller.user.id)
        .order_by(Note.updated_at.desc(), Note.id.desc())
    )
    return NoteListOut(
        items=[
            NoteSummaryOut(
                id=row.id, title=row.title, version=row.version, updated_at=row.updated_at
            )
            for row in result
        ]
    )


@router.post("", status_code=201, response_model=NoteOut, responses=_UNAUTHENTICATED)
async def create_note(note: NoteCreate, caller: CallerSession, db: DbSession) -> NoteOut:
    """Create a note owned by the caller, at version 1 (FR-011, FR-012, US2 scenario 1)."""
    inserted = await db.execute(
        insert(Note)
        .values(owner_id=caller.user.id, title=note.title, body=note.body)
        .returning(Note)
    )
    created = inserted.scalar_one()
    await db.commit()
    return _note_out(created)


@router.get(
    "/{id}",
    response_model=NoteOut,
    responses={**_UNAUTHENTICATED, **_NOT_FOUND},
    openapi_extra=_NOTE_ID_PARAMETER,
)
async def get_note(note_id: PathNoteId, caller: CallerSession, db: DbSession) -> NoteOut:
    """One of the caller's notes (US3 scenario 2); anything else is 404 (FR-018)."""
    found = await db.execute(
        select(Note).where(Note.id == note_id, Note.owner_id == caller.user.id)
    )
    note = found.scalar_one_or_none()
    if note is None:
        raise _note_not_found()
    return _note_out(note)


@router.put(
    "/{id}",
    response_model=NoteOut,
    responses={**_UNAUTHENTICATED, **_NOT_FOUND},
    openapi_extra=_NOTE_ID_PARAMETER,
)
async def save_note(
    note_id: PathNoteId, edit: NoteUpdate, caller: CallerSession, db: DbSession
) -> NoteOut:
    """Save title and body; version becomes stored version + 1 (US3 scenario 1, FR-019).

    One statement finds the caller's note and changes it, so concurrent saves each add 1 and a
    note that is not the caller's is never touched. `edit.version` is not compared yet.
    """
    saved = await db.execute(
        update(Note)
        .where(Note.id == note_id, Note.owner_id == caller.user.id)
        .values(
            title=edit.title,
            body=edit.body,
            version=Note.version + 1,
            updated_at=func.now(),
        )
        .returning(Note)
        .execution_options(synchronize_session=False)
    )
    note = saved.scalar_one_or_none()
    if note is None:
        await db.rollback()
        raise _note_not_found()
    await db.commit()
    return _note_out(note)
