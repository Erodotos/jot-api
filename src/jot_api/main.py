"""FastAPI application entry point. Routes are added per docs/openapi.yaml in the planning repo."""

from fastapi import FastAPI

from jot_api import errors
from jot_api.auth import routes as auth_routes
from jot_api.config import Settings, get_settings
from jot_api.notes import routes as notes_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Without `settings`, they are read from the environment on first use."""
    app = FastAPI(title="jot API", version="1.0.0", openapi_url="/api/openapi.json", docs_url=None)
    if settings is not None:
        # Routes read settings through `Depends(get_settings)`; point them at these.
        app.dependency_overrides[get_settings] = lambda: settings
    errors.install(app, lambda: (settings or get_settings()).app_origins)
    app.include_router(auth_routes.router)
    app.include_router(auth_routes.me_router)
    app.include_router(notes_routes.router)
    return app


app = create_app()
