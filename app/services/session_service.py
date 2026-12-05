"""
Session management and memory orchestration.

This service encapsulates common operations around session ID resolution,
cookie semantics, and conversation memory (history/persona/scene and
AIMS-related snapshots). It is intentionally lightweight and keeps parity
with existing behavior in app.main.

Design goals:
- Pure-Python, no FastAPI dependency (accept request-like objects when needed)
- Easy to unit test and mock
- No behavior changes vs. existing main.py logic
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from app.chat_roles import ROLE_ASSISTANT, ROLE_USER

logger = logging.getLogger(__name__)

# Single-flight guard for prune_expired. It runs in a worker thread now rather than on the
# event loop, so two overlapping requests could otherwise prune concurrently and race each
# other's read-modify-write of the GCS persona index. Module-level because SessionService
# is constructed per request.
_PRUNE_LOCK = threading.Lock()


@dataclass(frozen=True)
class CookieSettings:
    name: str
    secure: bool
    samesite: str
    max_age: int


class SessionService:
    def __init__(
        self,
        store: Any,
        *,
        cookie: CookieSettings,
        memory_enabled: bool,
        memory_max_turns: int,
        memory_ttl_seconds: int,
    ) -> None:
        self._store = store
        self.cookie = cookie
        self.memory_enabled = memory_enabled
        self.memory_max_turns = int(memory_max_turns)
        self.memory_ttl_seconds = int(memory_ttl_seconds)

    # -------- Session ID handling --------
    def ensure_session(self, request, body_session_id: str | None, user_info: dict | None = None) -> tuple[str, bool]:
        """Resolve or create a session id.
        Order: body.sessionId -> cookie -> generate new.
        Returns (session_id, set_cookie_flag).
        """
        sid = body_session_id or (getattr(request, "cookies", {}) or {}).get(self.cookie.name)
        generated = False
        if not sid:
            sid = str(uuid.uuid4())
            generated = True
        # Initialize memory record if enabled
        if self.memory_enabled:
            now = time.time()
            mem = self._store.get(sid)
            if not mem:
                mem = {
                    "history": [],
                    "full_history": [],
                    "character": None,
                    "scene": None,
                    "updated": now,
                    "session_started": now,
                    "user_info": user_info,
                }
                self._store[sid] = mem
            else:
                # touch updated lazily; callers also update as needed
                mem.setdefault("updated", now)
                mem.setdefault("full_history", [])
                mem.setdefault("session_started", now)
                if user_info and not mem.get("user_info"):
                    mem["user_info"] = user_info
                    self._store[sid] = mem
        return sid, generated

    # -------- Memory helpers --------
    def get_mem(self, session_id: str) -> dict:
        if not (self.memory_enabled and session_id):
            return {}
        return self._store.get(session_id) or {}

    def update_persona_scene(self, session_id: str, character: str | None, scene: str | None) -> dict:
        if not (self.memory_enabled and session_id):
            return {}
        now = time.time()
        mem = self._store.get(session_id) or {"history": [], "character": None, "scene": None, "updated": now}
        if character:
            mem["character"] = character.strip()
        if scene:
            mem["scene"] = scene.strip()
        mem["updated"] = now
        self._store[session_id] = mem
        return mem

    @staticmethod
    def trim_history(history: list, max_turns: int) -> list:
        """Trim history to the last *max_turns* dialogue pairs.

        Coach entries are interleaved but should not count toward the
        turn budget.  We keep the last N user+assistant messages (where
        N = max_turns * 2) plus any coach messages that fall within
        that window.
        """
        # Count only dialogue (non-coach) entries
        dialogue_count = sum(1 for m in history if m.get("role") in (ROLE_USER, ROLE_ASSISTANT))
        max_dialogue = max_turns * 2
        if dialogue_count <= max_dialogue:
            return history

        # Walk backwards keeping last max_dialogue dialogue entries
        # plus any coach entries that appear between them.
        kept: list = []
        seen_dialogue = 0
        for entry in reversed(history):
            if entry.get("role") in (ROLE_USER, ROLE_ASSISTANT):
                if seen_dialogue >= max_dialogue:
                    break
                seen_dialogue += 1
            kept.append(entry)
        kept.reverse()
        return kept

    # TTL prune. Queued onto the request's BackgroundTasks by ChatOrchestrator and run in
    # Starlette's worker threadpool after the response has been sent.
    def prune_expired(self) -> None:
        if not self.memory_enabled:
            return
        if not _PRUNE_LOCK.acquire(blocking=False):
            logger.debug("prune_expired already running; skipping this turn")
            return
        try:
            from app.services.storage_service import storage_service
            now = time.time()
            cutoff = now - self.memory_ttl_seconds
            expired = []
            for sid, value in self._store.items():
                if not isinstance(value, dict) or not (
                    "history" in value or "full_history" in value
                ):
                    continue
                updated = value.get("updated")
                if isinstance(updated, (int, float)) and updated < cutoff:
                    expired.append((sid, updated))
            for sid, expected_updated in expired:
                mem = self._pop_if_still_expired(
                    sid, expected_updated=expected_updated, cutoff=cutoff
                )
                if not mem:
                    continue

                user_info = mem.get("user_info")
                user_id = user_info.get("identifier") if user_info else "anonymous"
                archive_data = {
                    **mem,
                    "session_id": sid,
                    "user_id": user_id,
                    "exported_via": "prune_expired",
                    "pruned_at": time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
                }
                if not archive_data.get("game_over") and "error_report" not in archive_data:
                    archive_data["exit_context"] = "abandoned"
                try:
                    # The atomic compare-and-delete claims only a session whose timestamp
                    # is still expired; archive that exact removed snapshot afterwards.
                    storage_service.upload_session(
                        sid, user_id, archive_data, finalize_persona_index=True
                    )
                except Exception as e:
                    logger.debug("Failed to archive session %s during prune: %s", sid, e)
        except Exception as e:
            # best-effort only
            logger.debug("Error during prune_expired: %s", e)
        finally:
            _PRUNE_LOCK.release()

    def _pop_if_still_expired(
        self, session_id: str, *, expected_updated: float, cutoff: float
    ) -> dict[str, Any] | None:
        compare_and_pop = getattr(self._store, "pop_if_expired", None)
        if callable(compare_and_pop):
            return compare_and_pop(
                session_id, expected_updated=expected_updated, cutoff=cutoff
            )

        # Test doubles and plain dict stores do not provide a cross-thread atomic
        # operation; keep their behavior guarded by a final freshness check.
        current = self._store.get(session_id)
        if (
            not isinstance(current, dict)
            or current.get("updated") != expected_updated
            or not isinstance(expected_updated, (int, float))
            or expected_updated >= cutoff
        ):
            return None
        return self._store.pop(session_id, None)

    # -------- HTTP cookie helper --------
    def apply_cookie(self, response, session_id: str) -> None:
        """Set the session cookie on a FastAPI Response-like object.

        Behavior-preserving extraction of the repeated set_cookie blocks from app.main.
        Silently ignores errors to match previous try/except.
        """
        try:
            response.set_cookie(
                key=self.cookie.name,
                value=session_id,
                max_age=self.cookie.max_age,
                httponly=True,
                secure=self.cookie.secure,
                samesite=self.cookie.samesite,
                path="/",
            )
        except Exception as e:
            # Best-effort only; ignore failures
            logger.debug("Failed to apply session cookie: %s", e)
