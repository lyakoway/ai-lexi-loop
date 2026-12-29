"""Per-user daily LLM usage counters (Stage 6.6.1).

The limit check lives inside the conditional UPDATE of ``try_reserve``,
so concurrent callers race safely without locks: the UPDATE only
matches rows still under the limit, and zero updated rows means "full"
(a fresh row is inserted once and the UPDATE retried, per the design).
Counters only — no request or answer content is ever stored here.
"""

import logging
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Update, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LlmUsageDaily
from app.repositories.errors import wrap_storage_errors

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LlmUsageSnapshot:
    """One user's accumulated spend for a day (zeros when nothing yet)."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost: float = 0.0


class LlmUsageRepository:
    """Data access for ``llm_usage_daily``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _reserve_statement(user_id: int, day: date, *, limit: int) -> Update:
        """The conditional +1 that is safe under concurrency."""
        return (
            update(LlmUsageDaily)
            .where(
                LlmUsageDaily.user_id == user_id,
                LlmUsageDaily.day == day,
                LlmUsageDaily.calls < limit,
            )
            .values(calls=LlmUsageDaily.calls + 1)
            .returning(LlmUsageDaily.calls)
        )

    async def try_reserve(self, user_id: int, day: date, *, limit: int) -> bool:
        """Reserve one call while the user stays under ``limit``.

        ``False`` means the limit is exhausted: the row exists with
        ``calls >= limit`` (or the fresh insert found it already there).
        """
        async with wrap_storage_errors():
            updated = await self._session.execute(
                self._reserve_statement(user_id, day, limit=limit)
            )
            if updated.first() is not None:
                return True
            # No row for (user, day) yet — or someone just filled it.
            await self._session.execute(
                insert(LlmUsageDaily)
                .values(user_id=user_id, day=day)
                .on_conflict_do_nothing(constraint="pk_llm_usage_daily")
            )
            retried = await self._session.execute(
                self._reserve_statement(user_id, day, limit=limit)
            )
            return retried.first() is not None

    async def add_usage(
        self,
        user_id: int,
        day: date,
        *,
        input_tokens: int,
        output_tokens: int,
        cost: float | None,
    ) -> None:
        """Accumulate one successful call's usage atomically.

        ``cost`` is skipped when the model was unpriced (NULL stays
        NULL-ish: the column keeps its previous value — or NULL — and
        the cost limit ignores it either way).
        """
        async with wrap_storage_errors():
            await self._session.execute(
                insert(LlmUsageDaily)
                .values(user_id=user_id, day=day)
                .on_conflict_do_nothing(constraint="pk_llm_usage_daily")
            )
            values: dict[str, object] = {
                "input_tokens": LlmUsageDaily.input_tokens + input_tokens,
                "output_tokens": LlmUsageDaily.output_tokens + output_tokens,
                "updated_at": func.now(),
            }
            if cost is not None:
                values["estimated_cost"] = (
                    func.coalesce(LlmUsageDaily.estimated_cost, 0.0) + cost
                )
            await self._session.execute(
                update(LlmUsageDaily)
                .where(
                    LlmUsageDaily.user_id == user_id,
                    LlmUsageDaily.day == day,
                )
                .values(**values)
            )

    async def spent_today(self, user_id: int, day: date) -> LlmUsageSnapshot:
        """The user's accumulated spend for the day; zeros when none."""
        async with wrap_storage_errors():
            result = await self._session.execute(
                select(LlmUsageDaily).where(
                    LlmUsageDaily.user_id == user_id,
                    LlmUsageDaily.day == day,
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return LlmUsageSnapshot()
            return LlmUsageSnapshot(
                calls=row.calls,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                estimated_cost=row.estimated_cost or 0.0,
            )

    async def spent_globally(self, day: date) -> int:
        """All users' reserved calls for the day (0 when nothing yet)."""
        async with wrap_storage_errors():
            result = await self._session.execute(
                select(func.coalesce(func.sum(LlmUsageDaily.calls), 0)).where(
                    LlmUsageDaily.day == day
                )
            )
            return int(result.scalar_one())
