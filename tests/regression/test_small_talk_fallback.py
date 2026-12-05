import logging
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.security.internal_api import internal_api_headers


@pytest.fixture(scope="module", autouse=True)
def local_aims_mapping_mock():
    """Module-scoped mock AIMS mapping to prevent 'Mock' object is not iterable errors."""
    mock_mapping = {
        "meta": {
            "per_step_classification_markers": {
                "Announce": {"linguistic": ["I recommend", "It's time for", "She/he is due for", "Today we will", "My recommendation is"]},
                "Inquire": {"linguistic": ["What concerns", "What have you heard", "What matters most", "How are you feeling about", "What would help"]},
                "Mirror": {"linguistic": ["It sounds like", "You're worried that", "I'm hearing", "You want", "You feel"]},
                "Secure": {"linguistic": ["It's your decision", "I'm here to support", "We can", "Options include", "If you'd prefer", "Here's what to expect"]}
            }
        }
    }
    with (
        patch("app.aims_engine.load_mapping", return_value=mock_mapping),
        patch("app.aims_mapping_loader.load_mapping", return_value=mock_mapping),
    ):
        yield mock_mapping


class FakeGeminiInvalidJSON:
    def __init__(self, project: str, region: str, model_id: str):
        pass

    @staticmethod
    def generate_text(*args, **kwargs):
        # Force invalid JSON to trigger retry -> fallback
        return "not-json"


client = TestClient(app, headers=internal_api_headers())


@pytest.fixture(autouse=True)
def enable_coaching(monkeypatch):
    import app.main as m
    from app.config import settings
    monkeypatch.setattr(settings, "PROJECT_ID", "proj")
    monkeypatch.setattr(settings, "REGION", "us-central1")
    monkeypatch.setattr(settings, "MODEL_ID", "gemini-3.6-flash")
    monkeypatch.setattr(settings, "AIMS_COACHING_ENABLED", True)
    
    # AIMS mapping mock is now handled globally by conftest.py
    
    # Mock at the GeminiGateway level since this uses coaching path
    class FakeGatewayInvalidJSON:
        def __init__(self, *args, **kwargs):
            pass
        
        @staticmethod
        async def generate_text_async(prompt: str, **kwargs) -> str:
            # Force invalid JSON to trigger retry -> fallback
            return "not-json"
        
        @staticmethod
        def generate_text(*args, **kwargs):
            # Force invalid JSON to trigger retry -> fallback
            return "not-json"
        
        @staticmethod
        def generate_text_json(*args, **kwargs):
            return "not-json"
    
    monkeypatch.setattr("app.services.gemini_gateway.GeminiGateway", FakeGatewayInvalidJSON)
    monkeypatch.setattr(m, "GeminiClient", FakeGatewayInvalidJSON)
    yield


def test_small_talk_fallback_produces_neutral_reply(caplog, monkeypatch):
    monkeypatch.setattr(settings, "AIMS_HEURISTIC_FALLBACK_ENABLED", True)
    caplog.set_level(logging.INFO)
    # Small talk / pleasantries that should classify as non-step
    msg = "Hello Sarah and Liam! So good to see you both — wow, he's getting so big!"

    r = client.post("/chat", json={"message": msg, "coach": True, "sessionId": "st1"})
    assert r.status_code == 200
    data = r.json()
    assert "reply" in data
    reply = data["reply"]
    # Technical reply-generation failure should not invent a new concern.
    assert reply.strip() != "Okay."
    assert reply == "Okay, thank you."

    # Coaching should indicate rapport allowed anytime
    coaching = data.get("coaching") or {}
    reasons = coaching.get("reasons") or []
    joined = " ".join(reasons).lower()
    assert "rapport/pleasantries" in joined
    assert "allowed anytime" in joined
