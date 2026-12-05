import time
from unittest.mock import MagicMock

from app.memory_store import InMemoryStore
from app.services.session_service import CookieSettings, SessionService


class RefreshingStore(InMemoryStore):
    def pop_if_expired(self, key, *, expected_updated, cutoff):
        mem = self.get(key)
        mem["updated"] = time.time()
        mem["history"].append({"role": "user", "content": "resumed"})
        self[key] = mem
        return super().pop_if_expired(
            key, expected_updated=expected_updated, cutoff=cutoff
        )


def test_prune_keeps_session_refreshed_before_compare_and_delete(monkeypatch):
    storage = MagicMock()
    monkeypatch.setattr("app.services.storage_service.storage_service", storage)
    store = RefreshingStore()
    store["sid"] = {
        "history": [],
        "full_history": [],
        "updated": time.time() - 120,
    }
    service = SessionService(
        store,
        cookie=CookieSettings(name="sid", secure=False, samesite="lax", max_age=60),
        memory_enabled=True,
        memory_max_turns=8,
        memory_ttl_seconds=60,
    )

    service.prune_expired()

    assert store.get("sid")["history"] == [
        {"role": "user", "content": "resumed"}
    ]
    storage.upload_session.assert_not_called()