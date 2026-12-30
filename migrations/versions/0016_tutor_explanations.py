"""per-user-context-free cache of tutor explanations

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-30

One row per (expression, prompt version, native language, target
language, level). An explanation depends only on the card and those
context values, so the row is shared by every learner who has been
served the expression; access control stays in the caller (progress
check before the cache read). No user_id — the meta-test from 6.5.3
leaves the table alone; it cascades from ``expressions``.

DOWNGRADE drops the table: explanations just regenerate on demand.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tutor_explanations",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("expression_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("native_language", sa.String(length=8), nullable=False),
        sa.Column("target_language", sa.String(length=8), nullable=False),
        sa.Column("level", sa.String(length=8), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["expression_id"],
            ["expressions.id"],
            name=op.f("fk_tutor_explanations_expression_id_expressions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tutor_explanations")),
        sa.UniqueConstraint(
            "expression_id",
            "prompt_version",
            "native_language",
            "target_language",
            "level",
            name="uq_tutor_explanations_cache_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("tutor_explanations")
