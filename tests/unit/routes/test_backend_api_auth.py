from fastapi.testclient import TestClient

from app.main import app
from app.security.internal_api import internal_api_headers


client = TestClient(app)


def test_history_requires_internal_backend_authentication():
    response = client.get("/history", params={"sessionId": "private-session"})

    assert response.status_code == 401


def test_health_check_remains_public():
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_history_accepts_internal_backend_authentication():
    response = client.get(
        "/history",
        params={"sessionId": "private-session"},
        headers=internal_api_headers(),
    )

    assert response.status_code == 200


def test_session_requires_and_accepts_internal_backend_authentication():
    payload = {
        "sessionId": "backend-auth-session",
        "character": "Test scenario",
        "scene": "Test scene",
    }

    unauthorized = client.post("/session", json=payload)
    assert unauthorized.status_code == 401

    authenticated = client.post(
        "/session", json=payload, headers=internal_api_headers()
    )
    assert authenticated.status_code == 200