from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.constants import ENDPOINT_SUMMARY
from app.security.internal_api import require_internal_api
from app.services.summary_service import build_summary
from app.constants import ENDPOINT_SUMMARY


def create_summary_router(
    *,
    settings: Any,
    logger: logging.Logger,
    get_memory_store: Callable[..., Any],
    gemini_client_cls: Any,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_internal_api)])

    @router.get(ENDPOINT_SUMMARY)
    async def summary(
        request: Request,
        sessionId: str | None = None,
        analysis: bool | None = False,
        memory_store=Depends(get_memory_store),
    ):
        """Return an aggregated AIMS summary for a session."""
        return await build_summary(
            session_id=sessionId,
            analysis=bool(analysis),
            memory_store=memory_store,
            memory_enabled=settings.MEMORY_ENABLED,
            settings=settings,
            logger=logger,
            app_state=request.app.state,
            gemini_client_cls=gemini_client_cls,
        )

    return router
