"""Contract error shape and the Origin/JSON request guard (T006, ADR 0005)."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from jot_api.config import Settings
from jot_api.errors import ApiError
from jot_api.main import create_app

DEV_ORIGINS = ["http://localhost:8080", "http://localhost:5173"]
GOOD = {"Content-Type": "application/json", "Origin": "http://localhost:8080"}
BAD_ORIGIN = {"error": {"code": "forbidden_origin", "message": "Origin not allowed."}}
NOT_JSON = {
    "error": {"code": "forbidden_origin", "message": "Content-Type must be application/json."}
}


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=8)


@pytest.fixture
def client() -> TestClient:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+asyncpg://unused@localhost/unused",
        app_origins=DEV_ORIGINS,
    )
    app = create_app(settings)

    @app.get("/api/probe")
    @app.post("/api/probe")
    @app.put("/api/probe")
    @app.patch("/api/probe")
    @app.delete("/api/probe")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/credentials")
    async def credentials(body: Credentials) -> dict[str, str]:
        return {"email": body.email}

    @app.get("/api/conflict")
    async def conflict() -> None:
        raise ApiError(409, "email_taken", "Email already registered.")

    @app.get("/api/nonstandard-status")
    async def nonstandard_status() -> None:
        raise HTTPException(status_code=499, detail="Client closed request.")

    @app.get("/api/boom")
    async def boom() -> None:
        raise RuntimeError("secret internals")

    return TestClient(app, raise_server_exceptions=False)


# --- Origin / JSON guard -------------------------------------------------------------------


@pytest.mark.parametrize("origin", DEV_ORIGINS)
def test_dev_origins_with_json_are_accepted(client: TestClient, origin: str) -> None:
    response = client.post(
        "/api/probe", headers={"Content-Type": "application/json", "Origin": origin}, json={}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example.com",
        "http://localhost:8081",  # same host, other port
        "https://localhost:8080",  # other scheme
        "http://localhost:8080.evil.example.com",  # prefix match must not pass
        "null",  # sandboxed iframes and some redirects
    ],
)
def test_foreign_origin_is_rejected(client: TestClient, origin: str) -> None:
    response = client.post(
        "/api/probe", headers={"Content-Type": "application/json", "Origin": origin}, json={}
    )

    assert response.status_code == 403
    assert response.json() == BAD_ORIGIN


def test_missing_origin_is_rejected(client: TestClient) -> None:
    response = client.post("/api/probe", headers={"Content-Type": "application/json"}, json={})

    assert response.status_code == 403
    assert response.json() == BAD_ORIGIN


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    ("headers", "status", "body"),
    [
        (GOOD, 200, {"ok": True}),
        ({**GOOD, "Origin": "https://evil.example.com"}, 403, BAD_ORIGIN),
        ({"Origin": DEV_ORIGINS[0]}, 403, NOT_JSON),
    ],
    ids=["accepted", "foreign-origin", "not-json"],
)
def test_every_state_changing_method_is_guarded(
    client: TestClient, method: str, headers: dict[str, str], status: int, body: object
) -> None:
    response = client.request(method, "/api/probe", headers=headers, content=b"{}")

    assert (response.status_code, response.json()) == (status, body)


def test_missing_content_type_is_rejected(client: TestClient) -> None:
    response = client.post("/api/probe", headers={"Origin": DEV_ORIGINS[0]})

    assert response.status_code == 403
    assert response.json() == NOT_JSON


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain", b'{"email": "a@b.c", "password": "longenough"}'),
        ("application/x-www-form-urlencoded", b"email=a%40b.c&password=longenough"),
        ("multipart/form-data; boundary=x", b"--x--"),
        ("application/jsonp", b"{}"),
        ("application/json-patch+json", b"[]"),
    ],
)
def test_non_json_bodies_are_rejected(client: TestClient, content_type: str, body: bytes) -> None:
    response = client.post(
        "/api/credentials",
        headers={"Origin": DEV_ORIGINS[0], "Content-Type": content_type},
        content=body,
    )

    assert response.status_code == 403
    assert response.json() == NOT_JSON


def test_json_with_charset_parameter_is_accepted(client: TestClient) -> None:
    response = client.post(
        "/api/probe",
        headers={"Origin": DEV_ORIGINS[0], "Content-Type": "Application/JSON; charset=utf-8"},
        content=b"{}",
    )

    assert response.status_code == 200


def test_safe_methods_need_neither_origin_nor_json(client: TestClient) -> None:
    response = client.get("/api/probe", headers={"Origin": "https://evil.example.com"})

    assert response.status_code == 200


# --- Error shape ---------------------------------------------------------------------------


def test_validation_error_is_422_with_fields(client: TestClient) -> None:
    response = client.post("/api/credentials", headers=GOOD, json={"password": "short"})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_failed"
    assert isinstance(body["error"]["message"], str)
    assert set(body["error"]["fields"]) == {"email", "password"}
    assert all(isinstance(m, str) and m for m in body["error"]["fields"].values())
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "fields"}


def test_malformed_json_is_422_on_body(client: TestClient) -> None:
    response = client.post("/api/credentials", headers=GOOD, content=b'{"email": ')

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert set(response.json()["error"]["fields"]) == {"body"}


def test_missing_body_is_422_on_body(client: TestClient) -> None:
    response = client.post("/api/credentials", headers=GOOD)

    assert response.status_code == 422
    assert set(response.json()["error"]["fields"]) == {"body"}


def test_unknown_route_is_404_not_found(client: TestClient) -> None:
    response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": "Not Found"}}


def test_api_error_uses_contract_shape_without_fields(client: TestClient) -> None:
    response = client.get("/api/conflict")

    assert response.status_code == 409
    assert response.json() == {
        "error": {"code": "email_taken", "message": "Email already registered."}
    }


def test_wrong_method_uses_contract_shape(client: TestClient) -> None:
    response = client.post("/api/conflict", headers=GOOD, json={})

    assert response.status_code == 405
    assert response.json() == {
        "error": {"code": "method_not_allowed", "message": "Method Not Allowed"}
    }
    assert response.headers["allow"] == "GET"


def test_nonstandard_status_still_uses_contract_shape(client: TestClient) -> None:
    response = client.get("/api/nonstandard-status")

    assert response.status_code == 499
    assert response.json() == {"error": {"code": "http_error", "message": "Client closed request."}}


def test_unhandled_exception_is_500_without_internals(client: TestClient) -> None:
    response = client.get("/api/boom")

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_server_error", "message": "Internal server error."}
    }
    assert "secret" not in response.text
