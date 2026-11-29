"""FastAPI application entry point. Routes are added per docs/openapi.yaml in the planning repo."""

from fastapi import FastAPI

app = FastAPI(title="jot API", version="1.0.0", openapi_url="/api/openapi.json", docs_url=None)
