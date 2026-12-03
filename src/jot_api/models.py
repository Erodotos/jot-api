"""Every model module, imported so their tables register on `Base.metadata`.

Import this (not the individual modules) wherever the full schema is needed, such as Alembic's
autogenerate. A new models module is added here and nowhere else.
"""

from jot_api.auth import models as auth_models
from jot_api.db import Base
from jot_api.notes import models as notes_models

__all__ = ["Base", "auth_models", "notes_models"]
