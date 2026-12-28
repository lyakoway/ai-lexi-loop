"""End-to-end bot scenarios: real dispatcher, middleware, services, database.

Reference copy of ``docs/roadmap/phase0_bot_truth.md`` (validated on commit
``0bf458f``): the tests state the DESIRED behaviour of Stage 6.4.10. On the
unmodified code 7 of 8 fail — that failure list is the specification.
"""

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from aiogram import Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardMarkup
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.api.app import create_app
from app.bot import texts
from app.bot.builder import create_dispatcher
from app.db.models import Expression, TutorConversation
from app.db.session import SessionFactory, session_scope
from app.repositories import (
    AnalyticsRepository,
    ApiTokenRepository,
    ProfileRepository,
    UserRepository,
)
from app.schemas.profile import ProfileCreate
from app.services.analytics import AnalyticsService
from app.services.profiles import ProfileService
from app.services.tokens import ApiTokenService
from tests.conftest import make_settings
from tests.integration.bot_harness import (
    TELEGRAM_ID,
    BotHarness,
    FakeTtsProvider,
    ScriptedLlmClient,
    install_error_capture,
)
from tests.integration.conftest import reset_database

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

#: The site address the test dispatcher hands out in /web links.
WEB_BASE_URL = "http://127.0.0.1:8010"


async def make_learner(session: Any, *, telegram_id: int = TELEGRAM_ID) -> int:
    """Register a user bound to ``telegram_id`` with an en/ru profile."""
    user, _ = await UserRepository(session).get_or_create_by_identity(
        "telegram", str(telegram_id)
    )
    await ProfileService(
        ProfileRepository(session), AnalyticsService(AnalyticsRepository(session))
    ).save_profile(
        user.id,
        ProfileCreate.model_validate(
            {
                "native_language": "ru",
                "target_language": "en",
                "level": "A2",
                "learning_goal": "travel",
                "topics": ["travel"],
                "preferred_accent": "us",
                "daily_study_minutes": 15,
                "new_items_per_day": 3,
                "lesson_time": "08:00",
                "review_time": "19:00",
                "timezone": "UTC",
            }
        ),
    )
    return user.id


@pytest_asyncio.fixture
async def learner_id(db_session: Any) -> int:
    """The INTERNAL id of a registered learner (unlike the Telegram id)."""
    internal_id = await make_learner(db_session)
    # The dispatcher opens its own sessions: they must see the learner.
    await db_session.commit()
    return internal_id


@pytest.fixture(scope="session")
def handler_errors() -> list[BaseException]:
    return []


@pytest.fixture(scope="session")
def llm() -> ScriptedLlmClient:
    return ScriptedLlmClient()


@pytest.fixture(scope="session")
def tts_provider() -> FakeTtsProvider:
    return FakeTtsProvider()


@pytest.fixture(scope="session")
def bot_dispatcher(
    migrated_db: None,  # migrations must exist before the middleware queries
    session_factory: SessionFactory,
    llm: ScriptedLlmClient,
    tts_provider: FakeTtsProvider,
    handler_errors: list[BaseException],
) -> Dispatcher:
    """ONE dispatcher per process: module routers attach to a single parent."""
    settings = make_settings(
        database_url=os.environ["TEST_DATABASE_URL"], web_base_url=WEB_BASE_URL
    )
    dispatcher = create_dispatcher(session_factory, llm, tts_provider, settings)
    install_error_capture(dispatcher, handler_errors)
    return dispatcher


@pytest_asyncio.fixture
async def bot_harness(
    bot_dispatcher: Dispatcher,
    handler_errors: list[BaseException],
    llm: ScriptedLlmClient,
    tts_provider: FakeTtsProvider,
) -> AsyncIterator[BotHarness]:
    llm.reset()
    tts_provider.calls = 0
    harness = BotHarness(bot_dispatcher, handler_errors)
    await harness.reset()
    yield harness
    await harness.reset()
    await harness.close()


async def test_every_handler_dependency_is_injectable(bot_harness: BotHarness) -> None:
    provided = await bot_harness.injectable_names()
    problems = bot_harness.unsatisfied_dependencies(provided)
    assert not problems, (
        "handlers declare REQUIRED parameters that nothing injects — aiogram "
        "passes middleware keys by name, there is no `data` argument: "
        f"{problems}"
    )


async def test_new_user_can_start_and_read_help(bot_harness: BotHarness) -> None:
    await bot_harness.message("/start")
    await bot_harness.message("/help")
    assert not bot_harness.new_errors
    assert len(bot_harness.sent_texts()) == 2


async def test_lesson_card_offers_the_listen_button_when_tts_is_enabled(
    bot_harness: BotHarness, learner_id: int
) -> None:
    await bot_harness.message("/lesson")
    assert not bot_harness.new_errors
    assert bot_harness.find_callback("tts~") is not None, bot_harness.keyboards()
    # The second card is rendered by a callback handler from FSM data.
    next_card = bot_harness.find_callback("lssn~next~")
    assert next_card is not None, "the first card has no «next» button"
    bot_harness.session.calls.clear()
    await bot_harness.callback(next_card)
    assert not bot_harness.new_errors
    assert bot_harness.find_callback("tts~") is not None, bot_harness.keyboards()


async def test_review_keyboard_never_contains_an_empty_row(
    bot_harness: BotHarness, learner_id: int, db_session: Any
) -> None:
    await bot_harness.message("/lesson")
    await db_session.execute(
        text(
            "UPDATE expression_progress SET next_review_at = now() - interval '1 hour'"
        )
    )
    await db_session.commit()
    await bot_harness.message("/review")
    assert not bot_harness.new_errors
    keyboards = bot_harness.keyboards()
    assert keyboards, "the review card was not sent"
    assert all(row for keyboard in keyboards for row in keyboard), keyboards


async def test_chat_dialog_runs_under_the_internal_user_id(
    bot_harness: BotHarness,
    learner_id: int,
    llm: ScriptedLlmClient,
    session_factory: SessionFactory,
) -> None:
    llm.enqueue(
        json.dumps(
            {
                "reply": "Almost! The past tense is needed here.",
                "correction": "I went to the store yesterday",
                "correction_note": "yesterday требует Past Simple",
            }
        )
    )
    await bot_harness.message("/chat")
    assert not bot_harness.new_errors, bot_harness.new_errors
    await bot_harness.message("I go to store yesterday")
    assert not bot_harness.new_errors, bot_harness.new_errors
    assert any("went" in sent for sent in bot_harness.sent_texts())
    await bot_harness.message("/history")
    assert not bot_harness.new_errors, bot_harness.new_errors
    await bot_harness.message("/close")
    assert not bot_harness.new_errors, bot_harness.new_errors

    async with session_scope(session_factory) as session:
        rows = (
            await session.execute(
                select(TutorConversation.user_id, TutorConversation.message_count)
            )
        ).all()
    # Bound to the internal id — never to the Telegram id.
    assert [(row.user_id, row.message_count) for row in rows] == [(learner_id, 2)]


async def test_generate_wizard_reaches_preview_and_accept(
    bot_harness: BotHarness,
    learner_id: int,
    llm: ScriptedLlmClient,
    session_factory: SessionFactory,
) -> None:
    llm.enqueue(
        json.dumps(
            {
                "expressions": [
                    {
                        "text": "Is the flight on time?",
                        "translation": "Рейс вылетает вовремя?",
                        "ipa": "ɪz ðə flaɪt ɒn taɪm",
                        "phonetic_hint_ru": "из зэ флАйт он тАйм",
                        "example": "Excuse me, is the flight on time?",
                        "example_translation": "Извините, рейс вылетает вовремя?",
                        "level": "A2",
                        "topic": "travel",
                    }
                ]
            }
        )
    )
    await bot_harness.message("/generate")
    topic = bot_harness.find_callback("gen~topic~")
    assert topic is not None, "no topic keyboard: " + str(bot_harness.sent_texts())
    await bot_harness.callback(topic)
    count = bot_harness.find_callback("gen~count~")
    assert count is not None, "no count keyboard"
    await bot_harness.callback(count)
    skip = bot_harness.find_callback("gen~skip_situation~")
    assert skip is not None, "no situation keyboard"
    await bot_harness.callback(skip)
    assert not bot_harness.new_errors, bot_harness.new_errors
    assert not any("Профиль не найден" in sent for sent in bot_harness.sent_texts())
    accept = bot_harness.find_callback("gen~accept~")
    assert accept is not None, "the wizard never reached the preview: " + " | ".join(
        bot_harness.sent_texts()
    )
    await bot_harness.callback(accept)
    assert not bot_harness.new_errors, bot_harness.new_errors

    async with session_scope(session_factory) as session:
        owned = await session.scalar(
            select(func.count())
            .select_from(Expression)
            .where(Expression.owner_user_id == learner_id)
        )
    assert owned == 1


async def test_plain_text_outside_any_flow_gets_a_hint(
    bot_harness: BotHarness, learner_id: int
) -> None:
    await bot_harness.message("привет")
    assert not bot_harness.new_errors
    assert bot_harness.sent_texts(), "the user got silence"


async def test_token_message_contains_real_line_breaks(
    bot_harness: BotHarness, learner_id: int
) -> None:
    await bot_harness.message("/token")
    assert not bot_harness.new_errors
    assert "\\n" not in bot_harness.sent_texts()[-1]


async def test_web_command_sends_a_login_link_the_site_accepts(
    bot_harness: BotHarness, learner_id: int, session_factory: SessionFactory
) -> None:
    """/web mints a token for the internal user and hides it in the link."""
    await bot_harness.message("/web")
    assert not bot_harness.new_errors
    sent = [call for call in bot_harness.session.calls if isinstance(call, SendMessage)]
    assert sent[-1].text == texts.WEB_LINK_TEXT
    markup = sent[-1].reply_markup
    assert isinstance(markup, InlineKeyboardMarkup)
    button = markup.inline_keyboard[0][0]
    assert button.text == texts.BTN_OPEN_SITE
    prefix = f"{WEB_BASE_URL}/#token="
    assert button.url is not None and button.url.startswith(prefix), button.url
    token = button.url[len(prefix) :]
    # The link carries a credential of the internal user, not the Telegram id.
    async with session_scope(session_factory) as session:
        resolved = await ApiTokenService(ApiTokenRepository(session)).resolve_user_id(
            token
        )
    assert resolved == learner_id

    # And the site accepts it: the page and the API both answer.
    app = create_app(make_settings(database_url=os.environ["TEST_DATABASE_URL"]))
    async with LifespanManager(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            page = await http.get("/")
            account = await http.get(
                "/api/v1/account", headers={"Authorization": f"Bearer {token}"}
            )
    assert page.status_code == 200
    assert account.json() == {"identities": ["telegram"]}


async def test_the_site_and_the_bot_are_one_account(
    bot_harness: BotHarness, session_factory: SessionFactory
) -> None:
    """A profile set up on the site is what the bot's /lesson builds from."""
    async with session_scope(session_factory) as session:
        await reset_database(session)
        user, _ = await UserRepository(session).get_or_create_by_identity(
            "telegram", str(TELEGRAM_ID)
        )
        issued = await ApiTokenService(ApiTokenRepository(session)).issue(user.id)

    app = create_app(make_settings(database_url=os.environ["TEST_DATABASE_URL"]))
    async with LifespanManager(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            setup = await http.put(
                "/api/v1/profile",
                headers={"Authorization": f"Bearer {issued.token}"},
                json={
                    "native_language": "ru",
                    "target_language": "en",
                    "level": "A2",
                    "learning_goal": "travel",
                    "topics": ["travel"],
                    "preferred_accent": "us",
                    "daily_study_minutes": 15,
                    "new_items_per_day": 3,
                    "lesson_time": "08:00",
                    "review_time": "19:00",
                    "timezone": "UTC",
                },
            )
    assert setup.status_code == 200, setup.text

    await bot_harness.message("/lesson")
    assert not bot_harness.new_errors
    sent = bot_harness.sent_texts()
    assert sent and "Карточка 1 из" in sent[-1], sent
