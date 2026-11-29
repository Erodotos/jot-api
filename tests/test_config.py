from pathlib import Path

import pytest

from jot_api.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"
DB_URL = "postgresql+asyncpg://jot:jot@localhost:5432/jot"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("APP_ORIGINS", "http://localhost:8080,http://localhost:5173")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    return monkeypatch


def test_settings_load_from_environment(env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.database_url == DB_URL
    assert settings.app_origins == ["http://localhost:8080", "http://localhost:5173"]
    assert settings.cookie_secure is False


def test_app_origins_trims_spaces_and_ignores_empty_entries(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ORIGINS", " https://jot.example.com , ,http://localhost:8080,")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.app_origins == ["https://jot.example.com", "http://localhost:8080"]


def test_cookie_secure_defaults_to_true(env: pytest.MonkeyPatch) -> None:
    env.delenv("COOKIE_SECURE")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.cookie_secure is True


def test_database_url_is_required(env: pytest.MonkeyPatch) -> None:
    env.delenv("DATABASE_URL")

    with pytest.raises(ValueError, match="database_url"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_env_example_documents_every_setting() -> None:
    with ENV_EXAMPLE.open() as f:
        lines = [line.strip() for line in f if line.strip() and not line.startswith("#")]
    keys = {line.split("=", 1)[0] for line in lines}

    assert {name.upper() for name in Settings.model_fields} <= keys
    assert "APP_ORIGINS=http://localhost:8080,http://localhost:5173" in lines
