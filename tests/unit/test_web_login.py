"""Tests of the web login: the ``/web`` command and the link it sends."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiogram.types import Message

from app.bot import texts
from app.bot.handlers import web as web_handlers
from app.core.config import Settings
from app.db.models import User
from app.repositories import StorageError
from app.services import ApiTokenService, TokenLimitError, UserService
from app.services.tokens import MAX_TOKENS_PER_USER, IssuedToken, web_login_url
from tests.conftest import make_settings

BASE_URL = "https://lexi.example.com"
TOKEN = "alex_" + "a" * 43
INTERNAL_USER_ID = 11
TELEGRAM_USER_ID = 12345


def test_web_login_url_keeps_the_token_in_the_fragment() -> None:
    """The fragment never reaches a server log or the Referer header."""
    assert web_login_url(BASE_URL, "alex_x") == f"{BASE_URL}/#token=alex_x"
    assert web_login_url(BASE_URL + "/", "alex_x") == f"{BASE_URL}/#token=alex_x"


def make_message() -> MagicMock:
    message = MagicMock(spec=Message)
    message.answer = AsyncMock()
    message.from_user = SimpleNamespace(id=TELEGRAM_USER_ID)
    return message


def make_services(token: str = TOKEN) -> tuple[AsyncMock, AsyncMock]:
    user_service = AsyncMock(spec=UserService)
    user_service.ensure_registered.return_value = (User(id=INTERNAL_USER_ID), False)
    token_service = AsyncMock(spec=ApiTokenService)
    token_service.issue.return_value = IssuedToken(token=token, id=7)
    return user_service, token_service


def make_settings_with_site(url: str = BASE_URL) -> Settings:
    return make_settings(web_base_url=url)


def sent_button(message: MagicMock) -> Any:
    message.answer.assert_awaited_once()
    markup = message.answer.await_args.kwargs["reply_markup"]
    rows = markup.inline_keyboard
    assert len(rows) == 1 and len(rows[0]) == 1
    return rows[0][0]


async def test_web_sends_a_login_link_button() -> None:
    message = make_message()
    user_service, token_service = make_services()

    await web_handlers.cmd_web(
        message, user_service, token_service, make_settings_with_site()
    )

    assert message.answer.await_args.args == (texts.WEB_LINK_TEXT,)
    button = sent_button(message)
    assert button.text == texts.BTN_OPEN_SITE
    assert button.url == f"{BASE_URL}/#token={TOKEN}"
    # The token is inside the link only — not in the message text.
    assert TOKEN not in texts.WEB_LINK_TEXT


async def test_web_issues_the_token_for_the_internal_user_id() -> None:
    message = make_message()
    user_service, token_service = make_services()

    await web_handlers.cmd_web(
        message, user_service, token_service, make_settings_with_site()
    )

    user_service.ensure_registered.assert_awaited_once_with(TELEGRAM_USER_ID)
    token_service.issue.assert_awaited_once_with(INTERNAL_USER_ID)


async def test_web_without_a_configured_site_says_so_and_issues_nothing() -> None:
    message = make_message()
    user_service, token_service = make_services()

    await web_handlers.cmd_web(message, user_service, token_service, make_settings())

    message.answer.assert_awaited_once_with(texts.WEB_DISABLED)
    token_service.issue.assert_not_awaited()


async def test_web_reports_the_token_limit() -> None:
    message = make_message()
    user_service, token_service = make_services()
    token_service.issue.side_effect = TokenLimitError("too many")

    await web_handlers.cmd_web(
        message, user_service, token_service, make_settings_with_site()
    )

    message.answer.assert_awaited_once_with(
        texts.TOKEN_LIMIT_REACHED.format(limit=MAX_TOKENS_PER_USER)
    )


async def test_web_reports_a_storage_failure() -> None:
    message = make_message()
    user_service, token_service = make_services()
    token_service.issue.side_effect = StorageError("db down")

    await web_handlers.cmd_web(
        message, user_service, token_service, make_settings_with_site()
    )

    message.answer.assert_awaited_once_with(texts.TOKEN_ISSUE_FAILED)


async def test_web_ignores_a_message_without_a_sender() -> None:
    message = make_message()
    message.from_user = None
    user_service, token_service = make_services()

    await web_handlers.cmd_web(
        message, user_service, token_service, make_settings_with_site()
    )

    message.answer.assert_not_awaited()
    token_service.issue.assert_not_awaited()


def test_help_lists_the_web_command() -> None:
    assert "/web" in texts.HELP_TEXT
