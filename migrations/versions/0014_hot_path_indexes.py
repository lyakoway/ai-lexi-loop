"""hot-path indexes: review queue, lesson history, analytics per user

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-28

Composite indexes for the queries that run on every lesson, review and
stats request and would otherwise scan a user's rows as the catalogue
grows. Names mirror the ``Index(...)`` entries in the ORM models
(exact strings, style of ``ix_analytics_events_user_occurred_at``):

- ``ix_expression_progress_user_next_review`` — the review queue
  (``/review``, ``GET /reviews/due``): user + next_review_at;
- ``ix_expression_progress_user_shown_at`` — lesson history and the
  "cards the user has seen" filter (``/lesson``);
- ``ix_analytics_events_user_name_occurred_at`` — per-user event counts
  behind ``/stats`` (user + event_name + occurred_at).

DOWNGRADE drops the indexes; queries keep working, just slower.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (name, table, columns) — the same tuples the ORM models declare.
INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "ix_expression_progress_user_next_review",
        "expression_progress",
        ("user_id", "next_review_at"),
    ),
    (
        "ix_expression_progress_user_shown_at",
        "expression_progress",
        ("user_id", "shown_at"),
    ),
    (
        "ix_analytics_events_user_name_occurred_at",
        "analytics_events",
        ("user_id", "event_name", "occurred_at"),
    ),
)


def upgrade() -> None:
    for name, table, columns in INDEXES:
        op.create_index(name, table, list(columns), unique=False)


def downgrade() -> None:
    for name, table, _columns in reversed(INDEXES):
        op.drop_index(name, table_name=table)
