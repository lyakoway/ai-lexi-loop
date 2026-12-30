"""Repository for the shared tutor-explanation cache (Stage 6.6.2).

The cache key is (expression, prompt version, native language, target
language, level): no user data in it, and the caller's access check
happens before any read here. Writes go inside a savepoint: a lost
insert race (another learner cached the same explanation a moment
earlier) rolls back only the savepoint and never breaks the caller's
answer.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TutorExplanation
from app.domain.srs import utc_now
from app.repositories.errors import wrap_storage_errors

logger = logging.getLogger(__name__)


class TutorExplanationRepository:
    """Data access for ``tutor_explanations``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self,
        *,
        expression_id: int,
        prompt_version: str,
        native_language: str,
        target_language: str,
        level: str,
        ttl_days: int,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """The cached payload for the key, or ``None`` (miss or expired).

        ``now`` is injectable so tests can expire rows without sleeping.
        """
        async with wrap_storage_errors():
            row = await self._session.execute(
                select(TutorExplanation).where(
                    TutorExplanation.expression_id == expression_id,
                    TutorExplanation.prompt_version == prompt_version,
                    TutorExplanation.native_language == native_language,
                    TutorExplanation.target_language == target_language,
                    TutorExplanation.level == level,
                )
            )
            cached = row.scalar_one_or_none()
            if cached is None:
                return None
            moment = now if now is not None else utc_now()
            if moment - cached.created_at > timedelta(days=ttl_days):
                return None
            return dict(cached.payload)

    async def put(
        self,
        *,
        expression_id: int,
        prompt_version: str,
        native_language: str,
        target_language: str,
        level: str,
        payload: dict[str, Any],
    ) -> None:
        """Insert the payload; a lost unique race is not an error.

        The savepoint keeps the caller's transaction intact when the
        insert conflicts (another writer cached it first).
        """
        async with wrap_storage_errors():
            try:
                async with self._session.begin_nested():
                    self._session.add(
                        TutorExplanation(
                            expression_id=expression_id,
                            prompt_version=prompt_version,
                            native_language=native_language,
                            target_language=target_language,
                            level=level,
                            payload=payload,
                        )
                    )
                    await self._session.flush()
            except IntegrityError:
                logger.info(
                    "tutor explanation cache race, keeping the existing row "
                    "expression_id=%s prompt_version=%s",
                    expression_id,
                    prompt_version,
                )
