"""FastAPI application entry point. Routes are added per docs/openapi.yaml in the planning repo."""

from fastapi import FastAPI

from jot_api import errors
from jot_api.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Without `settings`, they are read from the environment on first use."""
    app = FastAPI(title="jot API", version="1.0.0", openapi_url="/api/openapi.json", docs_url=None)
    errors.install(app, lambda: (settings or get_settings()).app_origins)
    return app


app = create_app()
