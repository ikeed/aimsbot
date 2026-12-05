import json

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.security.internal_api import internal_api_headers

client = TestClient(app, headers=internal_api_headers())


def test_chat_validation_empty_message():
    # Empty message should fail Pydantic validation with 422
    r = client.post("/chat", json={"message": ""})
    assert r.status_code == 422
    data = r.json()
    assert "error" in data
    assert data["error"]["code"] == 422
    assert data["error"]["message"] == "Request validation failed"


def test_chat_size_limit_rejected(monkeypatch):
    # Ensure env values are present for route checks
    monkeypatch.setattr(settings, "PROJECT_ID", "proj")

    big = "a" * 2049
    r = client.post("/chat", json={"message": big})
    assert r.status_code == 400
    data = r.json()
    assert data["error"]["code"] == 400
    assert "Message too large" in data["error"]["message"]


def test_chat_missing_project_id(monkeypatch):
    # Force settings.PROJECT_ID to None and verify 500 structured error
    monkeypatch.setattr(settings, "PROJECT_ID", None)

    r = client.post("/chat", json={"message": "hello"})
    assert r.status_code == 500
    data = r.json()
    assert "error" in data
    assert data["error"]["code"] == 500
    # message comes from our detail mapping (normalize to lowercase)
    assert "project_id not set" in json.dumps(data).lower()


def test_chat_success_with_mock(monkeypatch):
    # Mock the async gemini helper function used by legacy chat handler
    from app.services import gemini_helpers

    # Mock the async function that actually makes the API call
    async def fake_gemini_call(*args, **kwargs):
        prompt = kwargs.get('prompt', 'ping')
        return f"echo: {prompt}"

    # Ensure env values are present for route checks
    monkeypatch.setattr(settings, "PROJECT_ID", "test-project")
    monkeypatch.setattr(settings, "REGION", "us-central1")
    monkeypatch.setattr(settings, "MODEL_ID", "gemini-3.6-flash")
    
    # Force legacy path to ensure our mock is used
    monkeypatch.setattr(settings, "AIMS_COACHING_ENABLED", False)

    # Mock the async function used by the handler
    monkeypatch.setattr(gemini_helpers, "agemini_call_with_fallback_text", fake_gemini_call)

    r = client.post("/chat", json={"message": "ping"})
    assert r.status_code == 200
    data = r.json()
    # The mock should echo back the full prompt which includes system instruction + user message
    assert data["reply"].startswith("echo: ")
    assert "ping" in data["reply"]  # User message should be in the prompt
    # Model may be the configured MODEL_ID or a fallback; with mocked gemini
    # calls the global _LAST_MODEL_USED may carry over from prior tests.
    assert isinstance(data["model"], str)
    assert isinstance(data["latencyMs"], int)
