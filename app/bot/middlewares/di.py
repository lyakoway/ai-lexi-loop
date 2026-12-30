"""Dependency-injection middleware.

Opens one database session per Telegram update and exposes the session
and ready-made services to handlers through aiogram's dependency
injection data, so handlers stay free of storage code. The session is
transactional: it commits when the handler succeeds and rolls back when
it raises (see ``session_scope``); analytics events share that
transaction.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from app.core.config import Settings, get_settings
from app.core.context import request_id_var
from app.db.session import SessionFactory, session_scope
from app.integrations.llm.client import StructuredLlmClient
from app.integrations.tts.provider import TtsProvider
from app.repositories import (
    AnalyticsRepository,
    ApiTokenRepository,
    ExpressionProgressRepository,
    ExpressionRepository,
    ProfileRepository,
    TutorExplanationRepository,
    UserGeneratedExpressionRepository,
    UserRepository,
)
from app.services import (
    AnalyticsService,
    ApiTokenService,
    ChatService,
    LessonService,
    PlacementService,
    ProfileService,
    QuizService,
    ReviewService,
    StatsService,
    TutorService,
    UserService,
)
from app.services.tts import TtsService
from app.services.tutor import GenerationService

logger = logging.getLogger(__name__)


class DbSessionMiddleware(BaseMiddleware):
    """Provide per-update session, application services and the LLM client."""

    def __init__(
        self,
        session_factory: SessionFactory,
        llm_client: StructuredLlmClient | None = None,
        tts_provider: TtsProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._llm_client = llm_client
        self._tts_provider = tts_provider
        # None keeps old call sites working: they fall back to the cached
        # settings. The application always passes its own instance.
        self._settings = settings

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        settings = self._settings if self._settings is not None else get_settings()
        update_id = getattr(event, "update_id", None)
        request_token = request_id_var.set(f"tg-{update_id}" if update_id else "-")
        started = time.monotonic()
        try:
            return await self._handle(handler, event, data, settings, update_id)
        finally:
            request_id_var.reset(request_token)
            logger.info(
                "tg_update update_id=%s duration_ms=%.1f",
                update_id,
                (time.monotonic() - started) * 1000,
            )

    async def _handle(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
        settings: Settings,
        update_id: int | None,
    ) -> Any:
        async with session_scope(self._session_factory) as session:
            analytics = AnalyticsService(AnalyticsRepository(session))
            # Deterministic idempotency key source for chat messages.
            data["tg_update_id"] = update_id
            data["session"] = session
            data["settings"] = settings
            data["user_service"] = UserService(UserRepository(session), analytics)
            data["profile_service"] = ProfileService(
                ProfileRepository(session), analytics
            )
            progress_repository = ExpressionProgressRepository(session)
            expression_repository = ExpressionRepository(session)
            data["lesson_service"] = LessonService(
                expression_repository, progress_repository, analytics
            )
            data["review_service"] = ReviewService(
                progress_repository, expression_repository, analytics
            )
            data["stats_service"] = StatsService(session, AnalyticsRepository(session))
            data["generation_service"] = GenerationService(
                data["profile_service"],
                expression_repository,
                UserGeneratedExpressionRepository(session),
                self._llm_client,
                analytics,
            )
            data["chat_service"] = ChatService(
                self._session_factory, self._llm_client, settings
            )
            data["quiz_service"] = QuizService(
                self._session_factory, self._llm_client, settings
            )
            data["placement_service"] = PlacementService(self._llm_client, settings)
            data["tts_service"] = TtsService(
                self._session_factory,
                self._tts_provider,
                settings.tts_cache_dir,
                default_voice=settings.tts_voice,
            )
            data["tts_available"] = self._tts_provider is not None
            data["token_service"] = ApiTokenService(ApiTokenRepository(session))
            data["tutor_service"] = TutorService(
                data["profile_service"],
                expression_repository,
                progress_repository,
                TutorExplanationRepository(session),
                self._llm_client,
                analytics,
                settings,
            )
            data["llm_client"] = self._llm_client
            return await handler(event, data)
