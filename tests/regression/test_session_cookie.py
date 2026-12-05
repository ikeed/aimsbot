from fastapi.testclient import TestClient

from app.main import app
from app.security.internal_api import internal_api_headers

client = TestClient(app, headers=internal_api_headers())


def test_cookie_issued_and_memory_persists(monkeypatch):
    """
    First call should set a session cookie. Second call should include previous
    history in the prompt that is sent to the Gemini client. We simulate the
    Gemini client with a fake that records the prompt it was called with.
    """
    from app.config import settings

    # Ensure env values are present for route checks
    monkeypatch.setattr(settings, "PROJECT_ID", "test-project")
    monkeypatch.setattr(settings, "REGION", "us-central1")
    monkeypatch.setattr(settings, "MODEL_ID", "gemini-3.6-flash")
    monkeypatch.setattr(settings, "AIMS_COACHING_ENABLED", False)
    # Ensure cookies work over http in TestClient by disabling the Secure flag
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)

    prompts = []

    # Mock at the GeminiGateway level since this uses legacy chat path
    class RecordingGateway:
        def __init__(self, *args, **kwargs):
            pass
        
        @staticmethod
        async def agenerate_text(prompt: str, *args, **kwargs):
            prompts.append(prompt)
            # Return a small reply to ensure it's stored in memory too
            return "ack"
        
        async def agenerate_text_json(self, prompt: str, *args, **kwargs):
            return await self.agenerate_text(prompt, *args, **kwargs)

        @staticmethod
        def generate_text(prompt: str, *args, **kwargs):
            import asyncio
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    prompts.append(prompt)
                    return "ack"
            except Exception:
                pass
            return "sync-not-used"
        
        def generate_text_json(self, prompt: str, *args, **kwargs):
            return self.generate_text(prompt, *args, **kwargs)
    
    monkeypatch.setattr("app.services.gemini_gateway.GeminiGateway", RecordingGateway)

    # 1) First call without sessionId should set a cookie
    r1 = client.post("/chat", json={"message": "ping"})
    assert r1.status_code == 200
    assert "set-cookie" in {k.lower() for k in r1.headers.keys()}
    data1 = r1.json()
    assert data1["reply"] == "ack"

    # 2) Second call should see previous history and include it in the prompt
    r2 = client.post("/chat", json={"message": "next"})
    assert r2.status_code == 200

    # Verify that the second prompt contains a history prefix with the prior user turn
    assert len(prompts) >= 2
    second_prompt = prompts[-1]
    assert "Doctor: ping" in second_prompt
    assert "Assistant: ack" in second_prompt
    assert second_prompt.rstrip().endswith("Assistant:")
