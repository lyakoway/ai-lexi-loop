"""AI tutor service: the first scenario, Explain Expression.

The service is deliberately narrow — an orchestrated pipeline, not an
agent. It loads only the data needed for one explanation (the card and
the learner's languages/level), asks the LLM for a schema-validated
answer and never mutates learning state: explaining cannot touch SRS,
progress or the profile. Expected failures come back as
:class:`TutorUnavailable` reasons instead of exceptions, mirroring the
``LessonUnavailable`` convention; only storage errors propagate.
"""

import logging
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from app.core.config import Settings
from app.db.models import Expression, Profile
from app.integrations.llm.client import StructuredLlmClient
from app.integrations.llm.exceptions import (
    LlmError,
    LlmOutputFormatError,
)
from app.integrations.llm.schemas import LlmMessage, LlmRequest
from app.repositories import (
    ExpressionProgressRepository,
    ExpressionRepository,
    TutorExplanationRepository,
)
from app.services.analytics import (
    TUTOR_EXPLAINED,
    AnalyticsService,
    EventSource,
)
from app.services.profiles import ProfileService
from app.services.tutor.outputs import ExplanationOut
from app.services.tutor.prompts import (
    EXPLAIN_PROMPT_VERSION,
    build_explanation_messages,
)

logger = logging.getLogger(__name__)

UnavailableReason = Literal[
    "profile_not_found",
    "expression_not_found",
    "input_too_large",
    "llm_disabled",
    "llm_error",
    "invalid_output",
]

#: Defensive upper bounds; dictionary rows are already bounded by the
#: schema, this guards against future data sources.
_MAX_EXPRESSION_TEXT = 200
_MAX_EXPRESSION_EXAMPLE = 2000


@dataclass(frozen=True)
class TutorExplanation:
    """A successful explanation together with the card it explains.

    ``cached`` marks an answer served from the shared cache (Stage
    6.6.2); the API response does not change — only analytics and the
    caller's logging see the flag.
    """

    explanation: ExplanationOut
    expression: Expression
    prompt_version: str
    cached: bool = False


@dataclass(frozen=True)
class TutorUnavailable:
    """Why no explanation could be produced."""

    reason: UnavailableReason


class TutorService:
    """Produces AI explanations; read-only with respect to user data."""

    def __init__(
        self,
        profiles: ProfileService,
        expressions: ExpressionRepository,
        progress: ExpressionProgressRepository,
        explanations: TutorExplanationRepository,
        llm_client: StructuredLlmClient | None,
        analytics: AnalyticsService,
        settings: Settings,
    ) -> None:
        self._profiles = profiles
        self._expressions = expressions
        self._progress = progress
        self._explanations = explanations
        self._llm_client = llm_client
        self._analytics = analytics
        self._settings = settings

    async def explain_expression(
        self,
        user_id: int,
        expression_id: int,
        *,
        source: EventSource = "telegram",
    ) -> TutorExplanation | TutorUnavailable:
        """Explain one expression for the user, or say why it cannot.

        Ownership: only expressions already served to this user
        (a progress row exists) can be explained; anything else is
        reported as not found, without revealing whether it exists.
        """
        profile = await self._profiles.get_profile(user_id)
        if profile is None:
            return await self._unavailable(
                user_id, expression_id, "profile_not_found", source
            )
        expression = await self._expressions.get_by_id(expression_id)
        if expression is None:
            return await self._unavailable(
                user_id, expression_id, "expression_not_found", source
            )
        served = await self._progress.get_by_pair(user_id, expression_id)
        if served is None:
            return await self._unavailable(
                user_id, expression_id, "expression_not_found", source
            )
        if (
            len(expression.text) > _MAX_EXPRESSION_TEXT
            or len(expression.example) > _MAX_EXPRESSION_EXAMPLE
        ):
            return await self._unavailable(
                user_id, expression_id, "input_too_large", source
            )
        # The shared cache after the access checks: the key has no user
        # data in it, so any learner served this expression may read it.
        cached_payload = await self._cache_get(expression, profile)
        explanation = None
        if cached_payload is not None:
            try:
                explanation = ExplanationOut.model_validate(cached_payload)
            except ValidationError:
                # A payload written by an older schema version: regenerate
                # instead of failing the request.
                logger.warning(
                    "tutor explanation cache payload invalid, regenerating "
                    "expression_id=%s",
                    expression_id,
                )
        if explanation is not None:
            await self._analytics.track(
                user_id,
                TUTOR_EXPLAINED,
                source,
                {
                    "expression_id": expression_id,
                    "prompt_version": EXPLAIN_PROMPT_VERSION,
                    "success": True,
                    "cached": True,
                },
            )
            logger.info(
                "tutor explanation cached user_id=%s expression_id=%s",
                user_id,
                expression_id,
            )
            return TutorExplanation(
                explanation=explanation,
                expression=expression,
                prompt_version=EXPLAIN_PROMPT_VERSION,
                cached=True,
            )
        if self._llm_client is None:
            return await self._unavailable(
                user_id, expression_id, "llm_disabled", source
            )

        system, user = build_explanation_messages(
            expression_text=expression.text,
            known_translation=expression.translation,
            example=expression.example,
            example_translation=expression.example_translation,
            topic=expression.topic,
            level=profile.level,
            native_language=profile.native_language,
            target_language=profile.target_language,
        )
        request = LlmRequest(
            messages=[
                LlmMessage(role="system", content=system),
                LlmMessage(role="user", content=user),
            ],
            prompt_version=EXPLAIN_PROMPT_VERSION,
            subject_user_id=user_id,
        )
        try:
            explanation = await self._llm_client.complete_structured(
                request, ExplanationOut
            )
        except LlmOutputFormatError:
            logger.warning(
                "tutor explanation output invalid, user_id=%s expression_id=%s",
                user_id,
                expression_id,
            )
            return await self._unavailable(
                user_id, expression_id, "invalid_output", source
            )
        except LlmError as error:
            logger.warning(
                "tutor explanation llm error user_id=%s expression_id=%s "
                "error_type=%s",
                user_id,
                expression_id,
                type(error).__name__,
            )
            return await self._unavailable(user_id, expression_id, "llm_error", source)

        # Best-effort cache write: a storage failure must never turn a
        # successful explanation into an error for the user.
        try:
            await self._explanations.put(
                expression_id=expression_id,
                prompt_version=EXPLAIN_PROMPT_VERSION,
                native_language=profile.native_language,
                target_language=profile.target_language,
                level=profile.level,
                payload=explanation.model_dump(mode="json"),
            )
        except Exception as error:
            logger.warning(
                "tutor explanation cache write failed user_id=%s error_type=%s",
                user_id,
                type(error).__name__,
            )

        await self._analytics.track(
            user_id,
            TUTOR_EXPLAINED,
            source,
            {
                "expression_id": expression_id,
                "prompt_version": EXPLAIN_PROMPT_VERSION,
                "success": True,
                "cached": False,
            },
        )
        logger.info(
            "tutor explanation ok user_id=%s expression_id=%s", user_id, expression_id
        )
        return TutorExplanation(
            explanation=explanation,
            expression=expression,
            prompt_version=EXPLAIN_PROMPT_VERSION,
        )

    async def _cache_get(
        self, expression: Expression, profile: Profile
    ) -> dict[str, object] | None:
        """The cached payload for this card and context, or ``None``."""
        return await self._explanations.get(
            expression_id=expression.id,
            prompt_version=EXPLAIN_PROMPT_VERSION,
            native_language=profile.native_language,
            target_language=profile.target_language,
            level=profile.level,
            ttl_days=self._settings.tutor_explanation_cache_ttl_days,
        )

    async def _unavailable(
        self,
        user_id: int,
        expression_id: int,
        reason: UnavailableReason,
        source: EventSource,
    ) -> TutorUnavailable:
        """Track the failed attempt and return the typed reason."""
        await self._analytics.track(
            user_id,
            TUTOR_EXPLAINED,
            source,
            {
                "expression_id": expression_id,
                "prompt_version": EXPLAIN_PROMPT_VERSION,
                "success": False,
                "error": reason,
            },
        )
        return TutorUnavailable(reason=reason)
