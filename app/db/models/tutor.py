"""Shared cache of tutor explanations (Stage 6.6.2).

One row per (expression, prompt version, native language, target
language, level): an explanation depends only on the card and those
four context values — no user text goes in, so the row serves every
learner who has been served the same expression. Access control stays
where it was: the caller checks "this expression was served to this
user" **before** touching the cache.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TutorExplanation(Base):
    """A cached explanation payload for one (card, context) key."""

    __tablename__ = "tutor_explanations"
    __table_args__ = (
        UniqueConstraint(
            "expression_id",
            "prompt_version",
            "native_language",
            "target_language",
            "level",
            name="uq_tutor_explanations_cache_key",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )
    expression_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("expressions.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    native_language: Mapped[str] = mapped_column(String(8), nullable=False)
    target_language: Mapped[str] = mapped_column(String(8), nullable=False)
    level: Mapped[str] = mapped_column(String(8), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return (
            f"TutorExplanation(id={self.id!r}, expression_id={self.expression_id!r}, "
            f"prompt_version={self.prompt_version!r})"
        )
