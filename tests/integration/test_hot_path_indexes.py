"""Stage 6.5.3: the hot-path indexes exist at head and leave on downgrade.

The review queue, the lesson history and the per-user analytics counts
all filter by user first; the composite indexes (migration 0014, the
same names in the ORM models) keep those scans bounded. These tests
query ``pg_indexes`` — the database, not the models — and walk the
migration itself down and back up.
"""

import asyncio
import os

import pytest
from alembic import command
from sqlalchemy import bindparam, text

from app.db.session import SessionFactory, session_scope
from tests.integration.conftest import (
    TEST_DATABASE_URL,
    _alembic_config,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

#: table → index names that migration 0014 must create (and 0013 must not).
EXPECTED: dict[str, set[str]] = {
    "expression_progress": {
        "ix_expression_progress_user_next_review",
        "ix_expression_progress_user_shown_at",
    },
    "analytics_events": {"ix_analytics_events_user_name_occurred_at"},
}


async def _index_names(session_factory: SessionFactory) -> set[tuple[str, str]]:
    async with session_scope(session_factory) as session:
        result = await session.execute(
            text(
                "select tablename, indexname from pg_indexes "
                "where tablename in :tables"
            ).bindparams(bindparam("tables", expanding=True)),
            {"tables": sorted(EXPECTED)},
        )
        return {(table, name) for table, name in result.all()}


async def test_hot_path_indexes_exist_after_migration(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    found = await _index_names(session_factory)
    for table, indexes in EXPECTED.items():
        for name in indexes:
            assert (table, name) in found, f"missing index {name} on {table}"


async def test_downgrade_removes_the_hot_path_indexes(
    migrated_db: None,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: SessionFactory,
) -> None:
    # The session fixture restored DATABASE_URL after upgrading; alembic
    # needs it pointed at the test database for these commands. The
    # commands run in a worker thread: alembic's async env calls
    # asyncio.run(), which needs an event-loop-free thread.
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    config = _alembic_config()
    await asyncio.to_thread(command.downgrade, config, "0013")
    try:
        found = await _index_names(session_factory)
        for table, indexes in EXPECTED.items():
            for name in indexes:
                assert (table, name) not in found, f"{name} survived downgrade"
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
