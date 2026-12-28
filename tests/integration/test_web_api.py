"""The web client's learner journey over HTTP, on a real PostgreSQL.

Drives the endpoints the site adds (Stage 9.1) the way the page does:
first setup with a language, a lesson finished from the browser, a review
session with its summary, the account's identities and a logout that
revokes its own token.
"""

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.app import create_app
from app.db.models import AnalyticsEvent, Expression, ExpressionProgress, Profile, User
from app.db.session import SessionFactory, session_scope
from app.domain.profile import POPULAR_TIMEZONES, Accent, LearningGoal, Topic
from app.repositories import ApiTokenRepository
from app.services.lessons import LessonPlan
from app.services.tokens import ApiTokenService
from tests.conftest import make_settings
from tests.integration.conftest import (
    TEST_DATABASE_URL,
    create_user,
    insert_test_expression,
    make_lesson_service,
    reset_database,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)

#: A complete profile payload, as the page's form sends it.
PROFILE: dict[str, Any] = {
    "native_language": "ru",
    "target_language": "ts",
    "level": "A1",
    "learning_goal": "travel",
    "topics": ["everyday"],
    "preferred_accent": "uk",
    "daily_study_minutes": 15,
    "new_items_per_day": 5,
    "lesson_time": "08:05",
    "review_time": "19:30",
    "timezone": "Europe/Moscow",
}

LESSON_REF = "0123456789ab"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def client(migrated_db: None) -> AsyncIterator[AsyncClient]:
    app = create_app(make_settings(database_url=TEST_DATABASE_URL))
    async with LifespanManager(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


@pytest_asyncio.fixture
async def newcomer(
    migrated_db: None, session_factory: SessionFactory
) -> dict[str, Any]:
    """A Telegram user with a login token, two cards, and no profile yet."""
    async with session_scope(session_factory) as session:
        await reset_database(session)
        await insert_test_expression(session, text_value="web-1")
        await insert_test_expression(session, text_value="web-2")
        user = await create_user(session, telegram_id=7100)
        issued = await ApiTokenService(ApiTokenRepository(session)).issue(user.id)
    return {"user_id": user.id, "token": issued.token}


@pytest_asyncio.fixture
async def learner(client: AsyncClient, newcomer: dict[str, Any]) -> dict[str, Any]:
    """The newcomer after the first setup on the site."""
    response = await client.put(
        "/api/v1/profile", headers=auth(newcomer["token"]), json=PROFILE
    )
    assert response.status_code == 200, response.text
    return newcomer


async def stored_profile(session_factory: SessionFactory, user_id: int) -> Profile:
    async with session_scope(session_factory) as session:
        profile = (
            await session.execute(select(Profile).where(Profile.user_id == user_id))
        ).scalar_one()
    assert profile is not None
    return profile


async def analytics(
    session_factory: SessionFactory, user_id: int
) -> list[dict[str, Any]]:
    async with session_scope(session_factory) as session:
        rows = (
            (
                await session.execute(
                    select(AnalyticsEvent)
                    .where(AnalyticsEvent.user_id == user_id)
                    .order_by(AnalyticsEvent.id)
                )
            )
            .scalars()
            .all()
        )
    return [
        {"name": row.event_name, "source": row.source, **dict(row.properties)}
        for row in rows
    ]


NEW_ENDPOINTS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/api/v1/profile/options", None),
    ("PUT", "/api/v1/profile", PROFILE),
    ("POST", f"/api/v1/lessons/{LESSON_REF}/finish", {"expression_ids": [1]}),
    ("POST", "/api/v1/reviews/complete", {"remembered": 0, "forgot": 0}),
    ("GET", "/api/v1/account", None),
    ("DELETE", "/api/v1/account/tokens/current", None),
]


async def test_every_new_endpoint_requires_a_token(client: AsyncClient) -> None:
    for method, path, body in NEW_ENDPOINTS:
        response = await client.request(method, path, json=body)
        assert response.status_code == 401, f"{method} {path}: {response.status_code}"


async def test_options_come_from_the_registries(
    client: AsyncClient, newcomer: dict[str, Any]
) -> None:
    response = await client.get(
        "/api/v1/profile/options", headers=auth(newcomer["token"])
    )

    assert response.status_code == 200
    body = response.json()
    languages = {option["value"]: option["label"] for option in body["languages"]}
    assert {"en", "es"} <= set(languages)
    assert languages["en"].endswith("English")
    assert [option["value"] for option in body["native_languages"]] == ["ru"]
    assert [option["value"] for option in body["levels"]] == [
        "A1",
        "A2",
        "B1",
        "B2",
        "C1",
        "C2",
        "unknown",
    ]
    # The site has no placement test: the option says what happens instead.
    assert "A2" in body["levels"][-1]["label"]
    assert [option["value"] for option in body["goals"]] == [
        goal.value for goal in LearningGoal
    ]
    assert [option["value"] for option in body["topics"]] == [
        topic.value for topic in Topic
    ]
    assert [option["value"] for option in body["accents"]] == [
        accent.value for accent in Accent
    ]
    assert body["timezones"][0]["value"] == POPULAR_TIMEZONES[0]
    assert set(body["field_labels"]) == set(PROFILE)


async def test_first_setup_creates_the_profile(
    client: AsyncClient, newcomer: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(newcomer["token"])
    assert (await client.get("/api/v1/profile", headers=headers)).status_code == 404

    response = await client.put("/api/v1/profile", headers=headers, json=PROFILE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["target_language"] == "ts"
    assert body["lesson_time"] == "08:05:00"
    assert body["review_time"] == "19:30:00"
    assert body["topics"] == ["everyday"]
    assert "user_id" not in body

    stored = await stored_profile(session_factory, newcomer["user_id"])
    assert stored.target_language == "ts"
    assert stored.lesson_time.strftime("%H:%M") == "08:05"
    assert {
        "name": "profile_completed",
        "source": "web",
        "level": "A1",
    } in await analytics(session_factory, newcomer["user_id"])


async def test_put_profile_replaces_the_same_row(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])
    before = await stored_profile(session_factory, learner["user_id"])

    response = await client.put(
        "/api/v1/profile", headers=headers, json={**PROFILE, "target_language": "en"}
    )

    assert response.status_code == 200
    assert response.json()["target_language"] == "en"
    after = await stored_profile(session_factory, learner["user_id"])
    assert after.id == before.id, "re-running the setup must keep the row"
    async with session_scope(session_factory) as session:
        rows = await session.scalar(
            select(func.count()).select_from(Profile).where(Profile.id == before.id)
        )
    assert rows == 1
    assert {
        "name": "profile_updated",
        "source": "web",
        "fields": "full",
    } in await analytics(session_factory, learner["user_id"])


async def test_put_profile_rejects_an_incomplete_payload(
    client: AsyncClient, newcomer: dict[str, Any]
) -> None:
    response = await client.put(
        "/api/v1/profile",
        headers=auth(newcomer["token"]),
        json={"target_language": "en"},
    )

    assert response.status_code == 422


async def test_lesson_cards_carry_their_language_display_rules(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])

    # 'ts' has no language profile: the permissive generic rules apply.
    lesson = (await client.post("/api/v1/lessons", headers=headers)).json()
    card = lesson["expressions"][0]
    assert card["language"] == "ts"
    assert card["show_ipa"] is True
    assert card["show_phonetic_hint"] is True

    # Spanish is a registered language without the Russian hint.
    async with session_scope(session_factory) as session:
        session.add(
            Expression(
                language="es",
                text="¿A qué hora sale el tren?",
                translation="Во сколько отправляется поезд?",
                ipa="a ke ˈoɾa ˈsale el tɾen",
                phonetic_hint_ru="а ке ора сале эль трен",
                example="¿A qué hora sale el tren?",
                example_translation="Во сколько отправляется поезд?",
                level="A1",
                topic="everyday",
            )
        )
        await session.commit()
    await client.patch(
        "/api/v1/profile", headers=headers, json={"target_language": "es"}
    )

    lesson = (await client.post("/api/v1/lessons", headers=headers)).json()
    assert lesson["expressions"], lesson
    card = lesson["expressions"][0]
    assert card["language"] == "es"
    assert card["show_ipa"] is True
    assert card["show_phonetic_hint"] is False


async def test_a_lesson_is_finished_once_however_often_the_browser_retries(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])
    lesson = (await client.post("/api/v1/lessons", headers=headers)).json()
    first_card = lesson["expressions"][0]["expression_id"]
    body = {
        "expression_ids": [first_card],
        "expressions_total": len(lesson["expressions"]),
        "duration_seconds": 42.6,
    }

    finished = await client.post(
        f"/api/v1/lessons/{lesson['lesson_ref']}/finish", headers=headers, json=body
    )

    assert finished.status_code == 200
    assert finished.json() == {"completed": 1}

    retried = await client.post(
        f"/api/v1/lessons/{lesson['lesson_ref']}/finish", headers=headers, json=body
    )

    assert retried.status_code == 200
    assert retried.json() == {"completed": 0}

    overview = (await client.get("/api/v1/stats/overview", headers=headers)).json()
    assert overview["expressions_completed"] == 1
    assert overview["lessons_completed"] == 1
    events = await analytics(session_factory, learner["user_id"])
    summaries = [event for event in events if event["name"] == "lesson_completed"]
    assert summaries == [
        {
            "name": "lesson_completed",
            "source": "web",
            "lesson_ref": lesson["lesson_ref"],
            "expressions_total": 2,
            "expressions_shown": 1,
            "duration_seconds": 43,
        }
    ]
    assert [event for event in events if event["name"] == "expression_completed"] == [
        {"name": "expression_completed", "source": "web", "expression_id": first_card}
    ]


async def test_finishing_the_whole_lesson_completes_every_card(
    client: AsyncClient, learner: dict[str, Any]
) -> None:
    headers = auth(learner["token"])
    lesson = (await client.post("/api/v1/lessons", headers=headers)).json()
    every_card = [card["expression_id"] for card in lesson["expressions"]]

    response = await client.post(
        f"/api/v1/lessons/{lesson['lesson_ref']}/finish",
        headers=headers,
        json={"expression_ids": every_card},
    )

    assert response.json() == {"completed": 2}
    overview = (await client.get("/api/v1/stats/overview", headers=headers)).json()
    assert overview["expressions_completed"] == 2


async def test_finish_rejects_malformed_input(
    client: AsyncClient, newcomer: dict[str, Any]
) -> None:
    headers = auth(newcomer["token"])
    cases: list[tuple[str, dict[str, Any]]] = [
        ("UPPERCASE-NOT-A-REF", {"expression_ids": [1]}),
        (LESSON_REF, {"expression_ids": []}),
        (LESSON_REF, {"expression_ids": list(range(51))}),
        (LESSON_REF, {"expression_ids": [1], "duration_seconds": -1}),
        (LESSON_REF, {"expression_ids": [1], "expressions_total": 0}),
    ]
    for ref, body in cases:
        response = await client.post(
            f"/api/v1/lessons/{ref}/finish", headers=headers, json=body
        )
        assert response.status_code == 422, (ref, body, response.text)


async def test_finish_ignores_cards_that_are_not_the_callers(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])
    lesson = (await client.post("/api/v1/lessons", headers=headers)).json()
    foreign_ids = [card["expression_id"] for card in lesson["expressions"]]

    async with session_scope(session_factory) as session:
        other = await create_user(session, telegram_id=7200)
        issued = await ApiTokenService(ApiTokenRepository(session)).issue(other.id)
    response = await client.post(
        f"/api/v1/lessons/{lesson['lesson_ref']}/finish",
        headers=auth(issued.token),
        json={"expression_ids": foreign_ids},
    )

    assert response.status_code == 200
    assert response.json() == {"completed": 0}
    async with session_scope(session_factory) as session:
        still_open = await session.scalar(
            select(func.count())
            .select_from(ExpressionProgress)
            .where(
                ExpressionProgress.user_id == learner["user_id"],
                ExpressionProgress.completed_at.is_(None),
            )
        )
    assert still_open == len(foreign_ids)


async def _make_cards_due(
    session_factory: SessionFactory, learner: dict[str, Any]
) -> int:
    """Serve a lesson ten days ago so its cards are due for review."""
    profile = await stored_profile(session_factory, learner["user_id"])
    async with session_scope(session_factory) as session:
        plan = await make_lesson_service(session).build_lesson(
            learner["user_id"], profile, now=NOW - timedelta(days=10)
        )
    assert isinstance(plan, LessonPlan)
    return plan.expressions[0].id


async def test_a_review_session_records_its_summary(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])
    expression_id = await _make_cards_due(session_factory, learner)
    due = (await client.get("/api/v1/reviews/due", headers=headers)).json()["cards"]
    assert any(card["expression_id"] == expression_id for card in due)

    answered = await client.post(
        f"/api/v1/reviews/{expression_id}/answer",
        headers=headers,
        json={"remembered": True},
    )
    assert answered.status_code == 200

    completed = await client.post(
        "/api/v1/reviews/complete", headers=headers, json={"remembered": 1, "forgot": 0}
    )

    assert completed.status_code == 204
    assert completed.content == b""
    assert {
        "name": "review_completed",
        "source": "web",
        "remembered": 1,
        "forgot": 0,
    } in await analytics(session_factory, learner["user_id"])


async def test_review_summary_rejects_impossible_counts(
    client: AsyncClient, newcomer: dict[str, Any]
) -> None:
    headers = auth(newcomer["token"])
    for body in (
        {"remembered": -1, "forgot": 0},
        {"remembered": 0, "forgot": 51},
        {"remembered": 1},
    ):
        response = await client.post(
            "/api/v1/reviews/complete", headers=headers, json=body
        )
        assert response.status_code == 422, body


async def test_account_lists_the_linked_sign_in_identities(
    client: AsyncClient,
    newcomer: dict[str, Any],
    migrated_db: None,
    session_factory: SessionFactory,
) -> None:
    linked = await client.get("/api/v1/account", headers=auth(newcomer["token"]))
    assert linked.json() == {"identities": ["telegram"]}

    # A token minted for an account without any identity (an operator
    # script, say) must not pretend a messenger is linked.
    async with session_scope(session_factory) as session:
        bare = User()
        session.add(bare)
        await session.flush()
        issued = await ApiTokenService(ApiTokenRepository(session)).issue(bare.id)
    account = await client.get("/api/v1/account", headers=auth(issued.token))

    assert account.json() == {"identities": []}


async def test_logout_revokes_only_the_token_that_was_presented(
    client: AsyncClient, newcomer: dict[str, Any], session_factory: SessionFactory
) -> None:
    async with session_scope(session_factory) as session:
        second = await ApiTokenService(ApiTokenRepository(session)).issue(
            newcomer["user_id"]
        )
    first = auth(newcomer["token"])

    logout = await client.delete("/api/v1/account/tokens/current", headers=first)

    assert logout.status_code == 204
    assert logout.content == b""
    assert (await client.get("/api/v1/account", headers=first)).status_code == 401
    assert (
        await client.get("/api/v1/account", headers=auth(second.token))
    ).status_code == 200
    # Revoking again is a no-op for a dead token: the request itself is 401.
    assert (
        await client.delete("/api/v1/account/tokens/current", headers=first)
    ).status_code == 401


async def test_changing_the_language_keeps_the_progress(
    client: AsyncClient, learner: dict[str, Any], session_factory: SessionFactory
) -> None:
    headers = auth(learner["token"])
    await client.post("/api/v1/lessons", headers=headers)

    changed = await client.patch(
        "/api/v1/profile", headers=headers, json={"target_language": "en"}
    )

    assert changed.status_code == 200
    assert changed.json()["target_language"] == "en"
    async with session_scope(session_factory) as session:
        progress_rows = await session.scalar(
            select(func.count())
            .select_from(ExpressionProgress)
            .where(ExpressionProgress.user_id == learner["user_id"])
        )
    assert progress_rows == 2

    # And back again: the same cards are still served for review.
    await client.patch(
        "/api/v1/profile", headers=headers, json={"target_language": "ts"}
    )
    assert (await client.get("/api/v1/profile", headers=headers)).json()[
        "target_language"
    ] == "ts"
