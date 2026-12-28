"""The login-link script end to end: the link it prints actually opens the site."""

import importlib.util
import os
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import func, select

from app.db.models import ApiToken
from app.db.session import SessionFactory, session_scope
from app.repositories import ApiTokenRepository, UserRepository
from app.services.tokens import MAX_TOKENS_PER_USER, ApiTokenService
from tests.conftest import make_settings
from tests.integration.conftest import TEST_DATABASE_URL, reset_database

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "issue_web_link.py"
SITE = "http://127.0.0.1:8010"
TELEGRAM_ID = 7300


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("issue_web_link", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def printed_token(output: str) -> str:
    """The token on the last line of the output: after ``#token=`` or alone."""
    last_line = output.strip().splitlines()[-1]
    return last_line.rsplit("#token=", 1)[-1].strip()


async def test_script_prints_a_link_that_authenticates(
    script: ModuleType,
    migrated_db: None,
    session_factory: SessionFactory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with session_scope(session_factory) as session:
        await reset_database(session)
    settings = make_settings(database_url=TEST_DATABASE_URL, web_base_url=SITE)

    exit_code = await script.issue(settings, TELEGRAM_ID)

    assert exit_code == 0
    output = capsys.readouterr().out
    token = printed_token(output)
    assert output.strip().splitlines()[-1] == f"  {SITE}/#token={token}"
    assert token.startswith("alex_")

    async with session_scope(session_factory) as session:
        resolved = await ApiTokenService(ApiTokenRepository(session)).resolve_user_id(
            token
        )
        assert resolved is not None
        linked = await UserRepository(session).list_identity_providers(resolved)
    # A Telegram identity was bound, so the account works in the bot too.
    assert linked == ["telegram"]


async def test_script_prints_the_token_itself_when_no_site_is_configured(
    script: ModuleType,
    migrated_db: None,
    session_factory: SessionFactory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with session_scope(session_factory) as session:
        await reset_database(session)

    exit_code = await script.issue(make_settings(database_url=TEST_DATABASE_URL), 7301)

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "#token=" not in output
    assert printed_token(output).startswith("alex_")


async def test_script_stops_at_the_token_limit(
    script: ModuleType, migrated_db: None, session_factory: SessionFactory
) -> None:
    settings = make_settings(database_url=TEST_DATABASE_URL, web_base_url=SITE)
    async with session_scope(session_factory) as session:
        await reset_database(session)
    for _ in range(MAX_TOKENS_PER_USER):
        assert await script.issue(settings, TELEGRAM_ID) == 0

    assert await script.issue(settings, TELEGRAM_ID) == 2

    async with session_scope(session_factory) as session:
        tokens = await session.scalar(select(func.count()).select_from(ApiToken))
    assert tokens == MAX_TOKENS_PER_USER
