"""The budget layer around the LLM provider (Stage 6.6.1).

Refuses a paid call before the provider sees it when the learner's
daily cost limits are exhausted. Order of checks (per the design, which
is fixed):

1. no subject — pass through (eval judge calls are never budgeted);
2. soft checks against the accumulated day: tokens or estimated cost
   already at/over the limit;
3. the global call limit for the whole deployment;
4. the per-user call limit, reserved atomically;
5. the wrapped call — its exceptions propagate untouched; on success the
   usage is accumulated best-effort (a telemetry failure never turns a
   successful answer into an error).

Rejections happen below the observing layer on purpose: a budget
refusal is not a provider call and must not count as one. The typed
:class:`LlmBudgetExceeded` keeps the reason; services already turn any
``LlmError`` into their honest "AI unavailable" answers.
"""

import logging
from datetime import date
from typing import TYPE_CHECKING

from app.core.config import Settings
from app.core.metrics import inc_counter
from app.db.session import SessionFactory, session_scope
from app.domain.srs import utc_now
from app.integrations.llm.exceptions import LlmBudgetExceeded
from app.integrations.llm.schemas import LlmRequest, LlmResponse
from app.repositories.llm_usage import LlmUsageRepository

if TYPE_CHECKING:
    # Type-only: client.py composes this class, importing it here at
    # runtime would be a circular import.
    from app.integrations.llm.client import LlmClient

logger = logging.getLogger(__name__)


class BudgetedLlmClient:
    """Wraps an :class:`LlmClient` with the daily cost limits."""

    def __init__(
        self,
        inner: "LlmClient",
        session_factory: SessionFactory,
        settings: Settings,
    ) -> None:
        self._inner = inner
        self._session_factory = session_factory
        self._settings = settings

    async def complete(self, request: LlmRequest) -> LlmResponse:
        if request.subject_user_id is None:
            # No subject — no budget (judge calls in eval).
            return await self._inner.complete(request)

        subject = request.subject_user_id
        day: date = utc_now().date()
        settings = self._settings

        async with session_scope(self._session_factory) as session:
            usage = LlmUsageRepository(session)

            # Soft checks: the accumulated day already at/over a limit.
            spent = await usage.spent_today(subject, day)
            if (
                settings.llm_daily_token_limit > 0
                and spent.input_tokens + spent.output_tokens
                >= settings.llm_daily_token_limit
            ):
                self._reject(subject, "token_limit")
            if (
                settings.llm_daily_cost_limit_usd > 0
                and spent.estimated_cost >= settings.llm_daily_cost_limit_usd
            ):
                self._reject(subject, "cost_limit")

            # The deployment-wide limit.
            if settings.llm_global_daily_call_limit > 0:
                globally = await usage.spent_globally(day)
                if globally >= settings.llm_global_daily_call_limit:
                    self._reject(subject, "global_call_limit")

            # The per-user call limit, reserved atomically.
            if settings.llm_daily_call_limit > 0:
                reserved = await usage.try_reserve(
                    subject, day, limit=settings.llm_daily_call_limit
                )
                if not reserved:
                    self._reject(subject, "call_limit")

        try:
            response = await self._inner.complete(request)
        except Exception:
            # The reservation stays counted (a failed attempt paid for
            # nothing, but it is exactly the kind of loop the limit
            # exists to stop); no usage to accumulate without a result.
            raise
        await self._accumulate(subject, day, response)
        return response

    @staticmethod
    def _reject(subject: int, reason: str) -> None:
        """Count and raise; the caller's session closes on the way out."""
        inc_counter("llm_budget_rejections_total")
        logger.info("llm budget rejected user_id=%s reason=%s", subject, reason)
        raise LlmBudgetExceeded(reason)

    async def _accumulate(self, subject: int, day: date, response: LlmResponse) -> None:
        """Best-effort usage accumulation after a successful call."""
        usage = response.usage
        if usage is None:
            return
        input_tokens = usage.input_tokens or 0
        output_tokens = usage.output_tokens or 0
        if input_tokens == 0 and output_tokens == 0:
            return
        cost = _priced_cost(response.model, input_tokens, output_tokens)
        try:
            async with session_scope(self._session_factory) as session:
                await LlmUsageRepository(session).add_usage(
                    subject,
                    day,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost=cost,
                )
        except Exception as error:
            logger.warning(
                "llm usage accumulation failed user_id=%s error_type=%s",
                subject,
                type(error).__name__,
            )


def _priced_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """The call's cost when the model is priced, else ``None``."""
    from app.domain.pricing import cost_usd

    return cost_usd(model, input_tokens, output_tokens)
