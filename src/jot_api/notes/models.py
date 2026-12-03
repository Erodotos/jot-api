"""The `notes` table from specs/001-walking-skeleton/data-model.md."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from jot_api.db import Base

TITLE_MAX = 200
BODY_MAX = 100_000


class Note(Base):
    """A user's note. Version starts at 1; every successful save adds 1 and sets updated_at."""

    __tablename__ = "notes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(Text)
    # Raw Markdown (ADR 0006); rendered only in the browser.
    body: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # The API validates these first; the database refuses anything that slips past.
        CheckConstraint(f"char_length(title) <= {TITLE_MAX}", name="title_length"),
        CheckConstraint(f"char_length(body) <= {BODY_MAX}", name="body_length"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    def __repr__(self) -> str:
        return f"Note(id={self.id!r}, owner_id={self.owner_id!r}, version={self.version!r})"


# Serves the list: one owner's notes, newest edit first. Declared after the class so it can use
# the mapped columns (the naming convention cannot name a column expression, hence the name).
Index("ix_notes_owner_id_updated_at", Note.owner_id, Note.updated_at.desc())
