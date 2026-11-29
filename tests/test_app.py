from fastapi.testclient import TestClient

from jot_api.main import app


def test_unknown_route_returns_404() -> None:
    client = TestClient(app)
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
