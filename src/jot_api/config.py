"""Settings read from the environment (and `.env` in development)."""

from functools import lru_cache
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # SQLAlchemy URL using the asyncpg driver, e.g. postgresql+asyncpg://user:pass@host/db
    database_url: str
    # Origins allowed to send state-changing requests (ADR 0005), comma-separated in the env.
    app_origins: Annotated[list[str], NoDecode]
    # Mark the session cookie Secure; only false for plain-HTTP local development.
    cookie_secure: bool = True

    @field_validator("app_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
