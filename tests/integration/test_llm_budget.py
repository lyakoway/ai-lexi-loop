"""Integration tests of the LLM budget (Stage 6.6.1).

Real PostgreSQL: the atomic reservation under concurrency, usage
accumulation, day independence, priced ``estimated_cost`` telemetry,
and the honest degradation when a service meets an exhausted budget.
"""

import asyncio
import os
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import AnalyticsEvent, LlmCall, TutorConversation
from app.db.session import SessionFactory, session_scope
from app.domain.srs import utc_now
from app.integrations.llm.budget import BudgetedLlmClient
from app.integrations.llm.client import StructuredClient
from app.repositories import LlmUsageRepository
from app.services.tutor import ChatService, ChatUnavailable
from tests.conftest import FakeLlmClient, make_settings
from tests.integration.conftest import (
    TEST_DATABASE_URL,
    create_profile_row,
    reset_database,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

VALID_REPLY = (
    '{"reply": "Sounds good!", "correction": "", "correction_note": "", '
    '"better_alternative": "", "follow_up_question": ""}'
)


async def _fresh_user(session_factory: SessionFactory, telegram_id: int) -> int:
    async with session_scope(session_factory) as session:
        await reset_database(session)
        profile = await create_profile_row(session, telegram_id=telegram_id)
        return profile.user_id


async def test_fifty_concurrent_reserves_honour_the_limit(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    user_id = await _fresh_user(session_factory, 9601)
    day = utc_now().date()

    async def reserve() -> bool:
        async with session_scope(session_factory) as session:
            return await LlmUsageRepository(session).try_reserve(user_id, day, limit=10)

    results = await asyncio.gather(*[reserve() for _ in range(50)])

    assert results.count(True) == 10
    async with session_scope(session_factory) as session:
        snapshot = await LlmUsageRepository(session).spent_today(user_id, day)
    assert snapshot.calls == 10


async def test_usage_accumulates_and_days_are_independent(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    user_id = await _fresh_user(session_factory, 9602)
    today = utc_now().date()
    yesterday = today - timedelta(days=1)

    async with session_scope(session_factory) as session:
        usage = LlmUsageRepository(session)
        assert await usage.try_reserve(user_id, today, limit=10) is True
        await usage.add_usage(
            user_id,
            today,
            input_tokens=1000,
            output_tokens=500,
            cost=0.01,
        )
        await usage.add_usage(
            user_id,
            today,
            input_tokens=300,
            output_tokens=100,
            cost=None,
        )

    async with session_scope(session_factory) as session:
        usage = LlmUsageRepository(session)
        today_spent = await usage.spent_today(user_id, today)
        yesterday_spent = await usage.spent_today(user_id, yesterday)
        globally = await usage.spent_globally(today)

    assert today_spent.calls == 1
    assert today_spent.input_tokens == 1300
    assert today_spent.output_tokens == 600
    assert today_spent.estimated_cost == pytest.approx(0.01)
    # A different day starts from zero and its reservation is fresh.
    assert yesterday_spent.calls == 0
    assert yesterday_spent.input_tokens == 0
    assert globally == 1

    async with session_scope(session_factory) as session:
        usage = LlmUsageRepository(session)
        assert await usage.try_reserve(user_id, yesterday, limit=1) is True


async def test_recorder_fills_estimated_cost_for_priced_models(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    from app.integrations.llm.recorder import LlmCallRecorder

    await _fresh_user(session_factory, 9603)
    recorder = LlmCallRecorder(session_factory)
    await recorder.record(
        provider="openai_compatible",
        model="gpt-4o-mini",
        prompt_version="test_v1",
        status="ok",
        latency_ms=120.0,
        input_tokens=1000,
        output_tokens=1000,
        total_tokens=2000,
        error_type=None,
    )
    await recorder.record(
        provider="openai_compatible",
        model="never-heard-of-it",
        prompt_version="test_v1",
        status="ok",
        latency_ms=120.0,
        input_tokens=1000,
        output_tokens=1000,
        total_tokens=2000,
        error_type=None,
    )

    async with session_scope(session_factory) as session:
        # llm_calls is not user-bound and survives other tests, so the
        # rows are looked up by model, not by position.
        priced = await session.scalar(
            select(LlmCall).where(LlmCall.model == "gpt-4o-mini")
        )
        unpriced = await session.scalar(
            select(LlmCall).where(LlmCall.model == "never-heard-of-it")
        )
    mini_price = (1000 * 0.00015 + 1000 * 0.0006) / 1000
    assert priced is not None
    assert priced.estimated_cost == pytest.approx(mini_price)
    assert unpriced is not None
    assert unpriced.estimated_cost is None


async def test_exhausted_budget_surfaces_as_llm_error(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    """The call limit refused the call: honest degradation, no LLM call,
    the claim released, the failure tracked."""
    user_id = await _fresh_user(session_factory, 9604)
    today = utc_now().date()
    async with session_scope(session_factory) as session:
        usage = LlmUsageRepository(session)
        assert await usage.try_reserve(user_id, today, limit=1) is True
        assert await usage.try_reserve(user_id, today, limit=1) is False

    llm = FakeLlmClient([VALID_REPLY])
    chat_settings = make_settings(
        llm_chat_min_interval_seconds=0.0,
        llm_chat_claim_timeout_seconds=None,
        # The budget reads the limit from settings, so the burn below
        # must exhaust exactly this limit.
        llm_daily_call_limit=1,
    )
    # The same composition as production: the structured layer (with
    # complete_structured) wraps the budget around the provider.
    budgeted = StructuredClient(BudgetedLlmClient(llm, session_factory, chat_settings))
    service = ChatService(session_factory, budgeted, chat_settings)

    conversation = await service.start_chat(user_id, topic="everyday")
    assert not isinstance(conversation, ChatUnavailable)

    result = await service.send_message(
        user_id,
        conversation.id,
        "hello",
        client_request_id="budget-check-1",
    )

    assert isinstance(result, ChatUnavailable)
    assert result.reason == "llm_error"
    assert llm.requests == []  # the provider never saw the call

    async with session_scope(session_factory) as session:
        row = await session.get(TutorConversation, conversation.id)
        assert row is not None
        # The claim was released on the pre-LLM failure.
        assert row.generation_started_at is None
        event = await session.scalar(
            select(AnalyticsEvent)
            .where(
                AnalyticsEvent.user_id == user_id,
                AnalyticsEvent.event_name == "tutor_chat_message",
            )
            .order_by(AnalyticsEvent.id.desc())
        )
    assert event is not None
    assert event.properties["success"] is False


async def test_run_eval_completes_with_a_call_limit_of_one(
    migrated_db: None, session_factory: SessionFactory, tmp_path: Any
) -> None:
    """The judge calls are not budgeted: eval runs even at limit=1."""
    from pathlib import Path

    from app.eval import EvalConfig, run_eval

    fixtures_dir = Path(__file__).resolve().parents[1] / "eval" / "fixtures"
    settings = make_settings(
        database_url=TEST_DATABASE_URL,
        llm_chat_min_interval_seconds=0.0,
        llm_daily_call_limit=1,
    )
    config = EvalConfig(
        fixtures_dir=fixtures_dir,
        output_dir=tmp_path,
        mode="offline",
        models=[],
        limit=1,
        seed=7,
    )
    # Offline judge calls carry no subject: the budget ignores them.
    report = await run_eval(config, session_factory, settings)
    assert report is not None


async def test_build_llm_client_enforce_budget_switches_the_chain(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    """Live eval wiring skips the budget layer; production keeps it."""
    import httpx

    from app.integrations.llm.client import (
        ObservingLlmClient,
        build_llm_client,
    )
    from app.integrations.llm.recorder import LlmCallRecorder

    settings = make_settings(database_url=TEST_DATABASE_URL)
    recorder = LlmCallRecorder(session_factory)
    http_client = httpx.AsyncClient()
    budgeted = build_llm_client(
        settings, http_client, recorder, session_factory=session_factory
    )
    unbudgeted = build_llm_client(
        settings,
        http_client,
        recorder,
        session_factory=session_factory,
        enforce_budget=False,
    )
    await http_client.aclose()
    # StructuredClient -> ObservingLlmClient -> (Budgeted?) provider.
    observing_budgeted = budgeted._inner
    observing_unbudgeted = unbudgeted._inner
    assert isinstance(observing_budgeted, ObservingLlmClient)
    assert isinstance(observing_unbudgeted, ObservingLlmClient)
    assert type(observing_budgeted._inner).__name__ == "BudgetedLlmClient"
    assert type(observing_unbudgeted._inner).__name__ == "OpenAiCompatibleClient"
