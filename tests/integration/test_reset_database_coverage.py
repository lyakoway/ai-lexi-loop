"""The truncate list stays complete as the schema grows (Stage 6.5.3).

``reset_database`` truncates a fixed list of tables. This meta-test
walks the real ORM metadata, so a new user-bound table cannot silently
leak data between tests: a table with a ``user_id``/``owner_user_id``
column is either truncated explicitly, or its foreign key points at a
truncated table (``TRUNCATE ... CASCADE`` then reaches it), or — when
there is no foreign key at all — it must be named in the list itself.

Needs no database: pure metadata, like the schema it guards.
"""

import os
from typing import Any

import pytest
from sqlalchemy.sql.schema import Table

from app.db import models  # noqa: F401  (registers every table on Base.metadata)
from app.db.base import Base
from tests.integration.conftest import TRUNCATE_TABLES

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

#: Column names that mean "this row belongs to a learner".
USER_COLUMNS = ("user_id", "owner_user_id")


def _user_bound(table: Table) -> list[Any]:
    return [column for column in table.columns if column.name in USER_COLUMNS]


def test_every_user_bound_table_is_reached_by_reset_database() -> None:
    for table in Base.metadata.sorted_tables:
        columns = _user_bound(table)
        if not columns:
            continue
        if any(
            fk.column.table.name == "users"
            for column in columns
            for fk in column.foreign_keys
        ):
            # Truncated directly, or referencing a truncated table:
            # ``TRUNCATE ... CASCADE`` reaches it transitively.
            cascades = any(
                fk.column.table.name in TRUNCATE_TABLES
                for column in columns
                for fk in column.foreign_keys
            )
            assert table.name in TRUNCATE_TABLES or cascades, (
                f"{table.name} holds user data but reset_database cannot "
                "reach it: add a foreign key to a listed table or list it "
                "in TRUNCATE_TABLES"
            )
        else:
            # User data with no foreign key: only an explicit entry
            # cleans it up (today: analytics_events).
            assert table.name in TRUNCATE_TABLES, (
                f"{table.name} stores user ids without a foreign key; "
                "list it in TRUNCATE_TABLES explicitly"
            )


def test_analytics_events_has_no_user_foreign_key_and_is_listed() -> None:
    table = Base.metadata.tables["analytics_events"]
    assert table.columns["user_id"].foreign_keys == set()
    assert "analytics_events" in TRUNCATE_TABLES


def test_tables_without_user_data_stay_outside_the_rule() -> None:
    for name in ("llm_calls", "tts_calls", "tts_audio", "tutor_messages"):
        assert _user_bound(Base.metadata.tables[name]) == [], name
