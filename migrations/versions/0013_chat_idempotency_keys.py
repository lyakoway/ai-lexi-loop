"""chat idempotency keys: visible in-flight sends for concurrent replays

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-11

One row per keyed chat send. The winner of the ON CONFLICT race
proceeds to claim/LLM; concurrent duplicates see the pending row, wait
for completion and replay the saved answer instead of paying for a
second LLM call (or get the typed failure reason). The row is deleted
when the send fails before the LLM, so a retry stays a fresh attempt.

DOWNGRADE drops the table: pre-0013 replay via tutor_messages
(client_request_id) keeps working unchanged.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_idempotency_keys",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("conversation_id", sa.BigInteger(), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("request_text", sa.String(length=1000), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("reply_message_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_idempotency_keys")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_chat_idempotency_keys_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["tutor_conversations.id"],
            name=op.f("fk_chat_idempotency_keys_conversation_id_tutor_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reply_message_id"],
            ["tutor_messages.id"],
            name=op.f("fk_chat_idempotency_keys_reply_message_id_tutor_messages"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "client_request_id",
            name=op.f("uq_chat_idempotency_keys_user_conversation_request"),
        ),
    )


def downgrade() -> None:
    op.drop_table("chat_idempotency_keys")
