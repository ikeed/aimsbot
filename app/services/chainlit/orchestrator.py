import logging
import uuid
from typing import Any

from app.chainlit_thread_state import get_current_thread_record, set_current_thread_id
from app.chat_roles import (
    ROLE_ASSISTANT,
    ROLE_COACH,
    ROLE_SYSTEM,
    ROLE_USER,
    is_scenario_card,
)
from app.config import settings
from app.constants import (
    MSG_DUPLICATE_TAB,
    MSG_INTRO_REQUIRED,
    MSG_PERSONA_NAME,
    MSG_SESSION_ENDED,
    MSG_THREAD_BOUND,
)
from app.message_catalog import message as catalog_message
from app.message_catalog import message_list
from app.persona import DEFAULT_CHARACTER, DEFAULT_SCENE
from app.services.chainlit.backend_client import BackendClient
from app.services.chainlit.session_manager import SessionManager
from app.services.chainlit.ui_handler import UIHandler
from app.services.coaching_display import coaching_summary_text
from chainlit.context import context as cl_context
from chainlit.message import Message

logger = logging.getLogger(__name__)


class ChainlitOrchestrator:
    """Orchestrates the high-level flow of the Chainlit application."""

    def __init__(
        self,
        backend_client: BackendClient,
        ui_handler: UIHandler,
        session_manager: SessionManager,
    ):
        self.backend = backend_client
        self.ui = ui_handler
        self.session = session_manager

    async def handle_chat_start(self):
        """Main entry point for starting or resuming a chat session."""
        try:
            user_id = self.session.get_user_identifier()
            if not self._has_seen_intro_locally_or_persistently(user_id):
                logger.info("Chat start requires intro for user %s", user_id)
                self.session.intro_pending = True
                await self.ui.send_window_message({"type": MSG_INTRO_REQUIRED})
                return

            self.session.intro_pending = False
            if self.session.session_id and self.session.history:
                logger.info(
                    "Ignoring chat_start for existing Chainlit session: session_id=%s history_count=%s",
                    self.session.session_id,
                    len(self.session.history),
                )
                return

            # A fresh Chainlit socket (empty user session, new thread id) does
            # not mean the user wanted a fresh scenario: after a logout/login
            # or a redeploy gap, their persisted current thread may hold an
            # unfinished conversation. Resume it instead of starting over; a
            # finished session (gameOver) falls through to a new scenario.
            # Deliberate fresh starts are unaffected - the New Scenario flow
            # clears the pointer via ?aims_new=1 before this runs.
            recovered = get_current_thread_record(user_id)
            if (
                recovered
                and recovered.get("id") != self._get_thread_id()
                and not await self._persisted_thread_finished(recovered)
            ):
                logger.info(
                    "Recovering persisted current thread %s for user %s",
                    recovered.get("id"),
                    user_id,
                )
                await self.handle_session_resume(recovered)
                return

            await self._start_scenario_flow()
        except Exception as e:
            await self._report_error_silently(e, "handle_chat_start")
            await self.ui.show_error(catalog_message("chainlit.chat_start_error"))

    async def handle_user_message(self, message: Message):
        """Processes an incoming user message."""
        if self.session.session_ended:
            await self.ui.show_error(catalog_message("chainlit.session_ended"))
            return
        if self.session.intro_pending:
            await self.ui.send_window_message({"type": MSG_INTRO_REQUIRED})
            return

        raw_content = getattr(message, "content", "")
        content = (
            raw_content.strip()
            if isinstance(raw_content, str)
            else str(raw_content or "").strip()
        )
        if not content:
            await self.ui.show_error(catalog_message("chainlit.blank_message"))
            return

        # Update UI for user message
        await self.ui.send_user_message_update(message)

        # Update local history
        history = self.session.history
        history.append({"role": ROLE_USER, "content": content})
        self.session.history = history

        try:
            session_id = self.session.session_id
            if not session_id:
                raise RuntimeError("Missing Chainlit session id")

            # Call backend
            coach_enabled = bool(
                settings.CHAINLIT_COACH_DEFAULT
                if settings.CHAINLIT_COACH_DEFAULT is not None
                else settings.AIMS_COACHING_ENABLED
            )
            data = await self.backend.send_chat_message(
                message=content,
                session_id=session_id,
                character=self.session.character or DEFAULT_CHARACTER,
                scene=self.session.scene or DEFAULT_SCENE,
                user_info=self._get_user_info(),
                coach_enabled=coach_enabled,
            )

            # Handle response components
            await self._process_backend_response(data)

        except Exception as e:
            await self._report_error_silently(e, "handle_user_message")
            await self.ui.show_error(catalog_message("chainlit.generic_error", error=str(e)))

    async def _persisted_thread_finished(self, thread: dict[str, Any]) -> bool:
        """True only when the persisted thread's backend session is known to
        have reached endgame. Unknown (backend unreachable, session expired
        across a redeploy) counts as unfinished: resuming shows the thread's
        own history either way, while wrongly starting fresh discards it.
        """
        metadata = (thread or {}).get("metadata") or {}
        session_id = metadata.get("session_id") or (thread or {}).get("id")
        if not session_id:
            return False
        try:
            state = await self.backend.fetch_history_with_state(str(session_id))
            return (state or {}).get("gameOver") is True
        except Exception as e:
            logger.debug(
                "Could not determine finished state for %s (treating as unfinished): %s",
                session_id,
                e,
            )
            return False

    async def handle_session_resume(self, thread: dict[str, Any]):
        """Rehydrates session state from a resumed Chainlit thread."""
        try:
            user_id = self.session.get_user_identifier()
            if not self._has_seen_intro_locally_or_persistently(user_id):
                self.session.intro_pending = True
                await self.ui.send_window_message({"type": MSG_INTRO_REQUIRED})
                return

            metadata = (thread or {}).get("metadata") or {}
            thread_id = (thread or {}).get("id") or self._get_thread_id()

            # Resolve Session ID
            session_id = self._resolve_session_id(thread_id, metadata.get("session_id"))
            self.session.session_id = session_id

            if user_id and thread_id:
                set_current_thread_id(user_id, thread_id)

            connection_id = self._ensure_connection_id()
            needs_fresh_start = False

            # Sync with backend
            try:
                metadata_history = (
                    [
                        item
                        for item in metadata.get("history", [])
                        if isinstance(item, dict)
                    ]
                    if isinstance(metadata.get("history"), list)
                    else []
                )
                init_data = await self.backend.initialize_session(
                    session_id=session_id,
                    connection_id=connection_id,
                    persona_id=None,
                    user_info=self._get_user_info(),
                    character=metadata.get("character")
                    if isinstance(metadata.get("character"), str)
                    else None,
                    scene=metadata.get("scene")
                    if isinstance(metadata.get("scene"), str)
                    else None,
                    initial_card=self._recover_scenario_card(metadata_history),
                    force=self.session.query_params.get("force") == "true",
                )

                if init_data.get("alreadyActive"):
                    await self.ui.send_window_message({"type": MSG_DUPLICATE_TAB})
                    return

                if init_data.get("character"):
                    self.session.character = init_data.get("character")
                if init_data.get("scene"):
                    self.session.scene = init_data.get("scene")
                persona_name = init_data.get("personaName")
                if isinstance(persona_name, str) and persona_name.strip():
                    self.session.persona_name = persona_name.strip()
                if isinstance(persona_name, str) and persona_name.strip():
                    await self.ui.send_window_message(
                        {"type": MSG_PERSONA_NAME, "personaName": persona_name.strip()}
                    )

                # Always refresh history from backend source of truth
                history_state = await self.backend.fetch_history_with_state(
                    session_id, user_info=self._get_user_info()
                )
                self.session.history = history_state.get("history") or []
                if history_state.get("gameOver"):
                    self.session.session_ended = True
                    await self.ui.send_window_message({"type": MSG_SESSION_ENDED})
            except Exception as e:
                logger.warning(
                    "Failed to refresh history during resume for %s: %s", session_id, e
                )
                needs_fresh_start = True

            # Fallbacks for missing state
            if self.session.character is None:
                self.session.character = settings.CHARACTER_SYSTEM or DEFAULT_CHARACTER
            if self.session.scene is None:
                self.session.scene = settings.SCENE_OBJECTIVES or DEFAULT_SCENE

            if needs_fresh_start or not self.session.history:
                logger.warning(
                    "stale_resume_recovered: user=%s thread_id=%s session_id=%s needs_fresh_start=%s history_count=%s",
                    user_id,
                    thread_id,
                    session_id,
                    needs_fresh_start,
                    len(self.session.history or []),
                )
                logger.info(
                    "Resume for session %s produced no usable history; starting a fresh scenario flow",
                    session_id,
                )
                self.session.history = []
                await self._start_scenario_flow()
                return

        except Exception as e:
            await self._report_error_silently(e, "handle_session_resume")
            await self.ui.show_error(catalog_message("chainlit.resume_error"))

    async def handle_report_issue(self, reason: str):
        """Handles user-initiated issue reporting."""
        try:
            session_id = self.session.session_id
            if not session_id:
                raise RuntimeError("Missing Chainlit session id")

            await self.backend.report_issue(
                session_id=session_id, reason=reason, user_info=self._get_user_info()
            )
            self.session.session_ended = True
            self.session.history = []
            await self.ui.send_window_message({"type": MSG_SESSION_ENDED})
            await self.ui.show_error(catalog_message("chainlit.report_success"))
        except Exception as e:
            await self.ui.show_error(catalog_message("chainlit.report_error", error=str(e)))

    # --- Private Helpers ---
    async def _start_scenario_flow(self):
        logger.info("Starting scenario flow")
        connection_id = self._ensure_connection_id()
        session_id = self._resolve_session_id(self._get_thread_id())
        self.session.session_id = session_id

        await self._bind_thread(session_id)

        # Fetch history & recover persona
        history = await self.backend.fetch_history(
            session_id, user_info=self._get_user_info()
        )
        persona_id = self._recover_persona_from_history(history)

        # Init session
        logger.info("Initializing session with backend: %s", session_id)
        session_data = await self.backend.initialize_session(
            session_id=session_id,
            connection_id=connection_id,
            persona_id=persona_id,
            user_info=self._get_user_info(),
            force=self.session.query_params.get("force") == "true",
        )

        if session_data.get("alreadyActive"):
            await self.ui.send_window_message({"type": MSG_DUPLICATE_TAB})
            return
        await self._canonicalize_thread_url()

        logger.info("Session data received from backend.")
        logger.debug(
            "Character: %s, Scene: %s",
            session_data.get("character"),
            session_data.get("scene"),
        )
        # Update local state
        self.session.character = session_data.get("character")
        self.session.scene = session_data.get("scene")
        persona_name = session_data.get("personaName")
        if isinstance(persona_name, str) and persona_name.strip():
            self.session.persona_name = persona_name.strip()
        user_card = session_data.get("initialCard")

        await self._send_persona_name(persona_name)
        await self._name_thread(persona_name)

        if not self.session.history:
            self.session.history = history if history else []

        if history:
            logger.info("Injecting scenario into scene from history")
            self._inject_scenario_into_scene(history, user_card)
        else:
            logger.info("Presenting scenario card to UI")
            await self.ui.present_scenario_card(user_card)
            new_history = [{"role": ROLE_SYSTEM, "content": user_card}]
            self.session.history = new_history
            self._inject_scenario_into_scene(new_history, user_card)
            await self._send_persona_name(persona_name)

        logger.info("Running preflight checks")
        await self._run_preflight_checks()
        await self._send_persona_name(persona_name)
        logger.info("Startup flow complete")

    def _has_seen_intro_locally_or_persistently(self, user_id: str | None) -> bool:
        if self.session.local_intro_seen:
            return True
        if not user_id:
            return False

        try:
            from app.main import MEMORY_STORE

            # Legacy and current keys
            prefix = f"aims:{settings.APP_ENV}:intro_seen:"
            legacy_prefix = "aims:intro_seen:"
            key = f"{prefix}{user_id.strip().lower()}"
            legacy_key = f"{legacy_prefix}{user_id.strip().lower()}"

            value = MEMORY_STORE.get(key) or MEMORY_STORE.get(legacy_key)
            return bool(value.get("seen")) if isinstance(value, dict) else bool(value)
        except Exception as e:
            logger.debug(f"Error checking intro status in MEMORY_STORE: {e}")
            return False

    def _ensure_connection_id(self) -> str:
        cid = self.session.connection_id
        if not cid:
            cid = str(uuid.uuid4())
            self.session.connection_id = cid
        return cid

    def _resolve_session_id(
        self, thread_id: str | None, metadata_id: str | None = None
    ) -> str:
        current = self.session.session_id
        fixed = settings.FIXED_SESSION_ID or settings.SESSION_ID

        if fixed:
            return fixed
        if metadata_id:
            return metadata_id
        if thread_id:
            return thread_id
        return current or str(uuid.uuid4())

    def _get_user_info(self) -> dict[str, Any] | None:
        user = self.session.user
        if not user:
            return None
        return {"identifier": user.identifier, "metadata": user.metadata}

    @staticmethod
    def _get_thread_id() -> str | None:
        return getattr(getattr(cl_context, "session", None), "thread_id", None)

    async def _bind_thread(self, session_id: str):
        thread_id = self._get_thread_id()
        user = self.session.user
        if not thread_id or not user:
            return

        try:
            from chainlit.data import get_data_layer

            dl = get_data_layer()
            if not dl:
                return

            persisted = await dl.get_user(user.identifier) or await dl.create_user(user)
            if persisted:
                await dl.update_thread(
                    thread_id=thread_id,
                    user_id=persisted.id,
                    metadata={"session_id": session_id},
                )
                set_current_thread_id(user.identifier, thread_id)
        except Exception as e:
            logger.debug(f"Failed to bind thread (non-fatal): {e}")
            pass

    async def _name_thread(self, persona_name: str | None):
        """Name the sidebar thread after the scenario's persona.

        Without this, a thread only gets a name once the user sends their first
        message, so scenario threads that were opened but not yet typed into
        pile up in the sidebar as "Untitled Conversation".
        """
        thread_id = self._get_thread_id()
        name = (persona_name or "").strip() if isinstance(persona_name, str) else ""
        if not thread_id or not name:
            return
        try:
            from chainlit.data import get_data_layer

            dl = get_data_layer()
            if dl:
                await dl.update_thread(thread_id=thread_id, name=name)
        except Exception as e:
            logger.debug("Failed to name thread (non-fatal): %s", e)

    async def _canonicalize_thread_url(self):
        thread_id = self._get_thread_id()
        if not thread_id:
            return
        try:
            await self.ui.send_window_message(
                {"type": MSG_THREAD_BOUND, "threadId": thread_id}
            )
        except Exception as e:
            logger.debug("Failed to canonicalize thread URL (non-fatal): %s", e)

    @staticmethod
    def _recover_persona_from_history(history: list[dict[str, Any]]) -> str | None:
        for msg in history:
            content = msg.get("content", "")
            if (msg.get("role") or ROLE_ASSISTANT).lower().strip() in {
                ROLE_SYSTEM,
                ROLE_ASSISTANT,
            } and is_scenario_card(content):
                for line in content.splitlines():
                    for prefix in message_list("chainlit.scenario_name_prefixes"):
                        if line.startswith(prefix):
                            return line.replace(prefix, "").strip()
        return None

    @staticmethod
    def _recover_scenario_card(history: list[dict[str, Any]]) -> str | None:
        for msg in history:
            content = msg.get("content", "")
            if (msg.get("role") or ROLE_ASSISTANT).lower().strip() in {
                ROLE_SYSTEM,
                ROLE_ASSISTANT,
            } and is_scenario_card(content):
                return content
        return None

    def _inject_scenario_into_scene(
        self, history: list[dict[str, Any]], default_card: str
    ):
        scene = self.session.scene or ""
        if catalog_message("chainlit.scenario_details_marker") in scene:
            return

        card = self._recover_scenario_card(history) or default_card
        suffix = "\n\n" + catalog_message("chainlit.scenario_details_suffix", card=card)
        self.session.scene = scene + suffix

    async def _process_backend_response(self, data: dict[str, Any]):
        history = self.session.history

        # 1. Coaching
        coaching = data.get("coaching")
        if isinstance(coaching, dict):
            coach_text = coaching_summary_text(coaching)
            if coach_text:
                history.append({
                    "role": ROLE_COACH,
                    "content": coach_text,
                    "coaching_data": coaching,
                })
                await self.ui.send_coaching_message(coaching)

        # 2. Assistant Reply
        reply = data.get("reply")
        if reply:
            history.append({"role": ROLE_ASSISTANT, "content": reply})
            await self.ui.send_assistant_reply(
                reply, author_name=self.session.persona_name
            )

        # 3. Coach Post (Game Over)
        coach_post = data.get("coachPost")
        if isinstance(coach_post, dict):
            title = coach_post.get("title") or catalog_message("coaching.scenario_complete_marked")
            combined = "\n".join([title, *(coach_post.get("lines") or [])])
            await self.ui.send_coach_message(combined)
            self.session.session_ended = True
            await self.ui.send_window_message({"type": MSG_SESSION_ENDED})

        self.session.history = history

    async def _run_preflight_checks(self):
        if not await self.backend.check_health():
            await self.ui.show_error(catalog_message("chainlit.backend_unreachable"))
            return

        try:
            config = await self.backend.get_config()
            proj = (
                config.get("projectId")
                or config.get("project_id")
                or config.get("project")
            )
            if proj in (None, "", "<unset>"):
                await self.ui.show_error(catalog_message("chainlit.project_unset"))
        except Exception as e:
            logger.debug(f"Failed to check backend config during preflight: {e}")
            pass

        try:
            mc = await self.backend.check_model()
            if mc.get("available") is False:
                await self.ui.show_error(
                    catalog_message(
                        "chainlit.model_unavailable",
                        model_id=mc.get("modelId"),
                        region=mc.get("region"),
                    )
                )
        except Exception as e:
            logger.debug(f"Failed to check model availability during preflight: {e}")
            pass

    async def _report_error_silently(self, error: Exception, context: str):
        try:
            await self.backend.report_issue(
                session_id=self.session.session_id or f"error-{uuid.uuid4()}",
                reason=f"Auto-reported error in {context}: {str(error)}",
                user_info=self._get_user_info(),
            )
        except Exception as e:
            logger.error(f"Failed to report error silently: {e}")
            pass

    async def _send_persona_name(self, persona_name: Any) -> None:
        if isinstance(persona_name, str) and persona_name.strip():
            await self.ui.send_window_message(
                {"type": MSG_PERSONA_NAME, "personaName": persona_name.strip()}
            )
