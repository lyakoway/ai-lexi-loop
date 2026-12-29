"""Concurrency and reliability tests (Stage 6.4.9).

Deterministic races on a real PostgreSQL: same-key concurrent sends
(one LLM call, replays), close-vs-send in both orders, claim fencing
between two workers, TTS single-flight (in-process + DB backstop),
retry recovery, and a 50-request load burst through the API.
"""

import asyncio
import os
import time
import uuid
from typing import Any

import httpx
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.api.app import create_app
from app.db.models import (
    Expression,
    ExpressionProgress,
    TtsAudio,
    TutorConversation,
    TutorMessage,
)
from app.db.session import SessionFactory, session_scope
from app.repositories import ApiTokenRepository
from app.services.tokens import ApiTokenService
from app.services.tts import TtsService, TtsUnavailable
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
    '{"reply": "Sounds great!", "correction": "", "correction_note": "", '
    '"better_alternative": "", "follow_up_question": ""}'
)

EVAL_SETTINGS = make_settings(
    database_url=TEST_DATABASE_URL,
    llm_chat_min_interval_seconds=0.0,
    llm_timeout_seconds=0.01,
    llm_retry_attempts=0,
)


class SlowLlmClient(FakeLlmClient):
    """FakeLlmClient with a deterministic delay before each call."""

    def __init__(self, contents: list[str], delay: float) -> None:
        super().__init__(contents)
        self._delay = delay

    async def complete(self, request: Any) -> Any:
        await asyncio.sleep(self._delay)
        return await super().complete(request)


async def prepare_chat_user(
    session_factory: SessionFactory, telegram_id: int
) -> tuple[int, int]:
    """A fresh DB, a configured user; returns (user_id, conversation_id)."""
    async with session_scope(session_factory) as session:
        await reset_database(session)
        profile = await create_profile_row(session, telegram_id=telegram_id)
        user_id = profile.user_id
    service = ChatService(session_factory, FakeLlmClient([]), EVAL_SETTINGS)
    conversation = await service.start_chat(user_id, source="system")
    assert not isinstance(conversation, ChatUnavailable)
    return user_id, conversation.id


async def seed_tts_card(
    session_factory: SessionFactory, user_id: int, text: str
) -> int:
    async with session_scope(session_factory) as session:
        expression = Expression(
            owner_user_id=user_id,
            language="en",
            text=text,
            translation="перевод",
            ipa="ipa",
            phonetic_hint_ru="пОдсказка",
            example="example",
            example_translation="пример",
            level="A1",
            topic="everyday",
        )
        session.add(expression)
        await session.flush()
        session.add(ExpressionProgress(user_id=user_id, expression_id=expression.id))
        await session.flush()
        return expression.id


async def count_conversation_messages(
    session_factory: SessionFactory, conversation_id: int
) -> int:
    async with session_scope(session_factory) as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(TutorMessage)
                .where(TutorMessage.conversation_id == conversation_id)
            )
        ).scalar_one()


# ---------------------------------------------------------------------------
# Same-key concurrent sends → exactly one LLM call, the rest replay
# ---------------------------------------------------------------------------


async def test_concurrent_same_key_sends_replay(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    user_id, conversation_id = await prepare_chat_user(session_factory, 9500)
    llm = FakeLlmClient([VALID_REPLY] * 5)
    service = ChatService(session_factory, llm, EVAL_SETTINGS)

    results = await asyncio.gather(
        *(
            service.send_message(
                user_id,
                conversation_id,
                "hello there",
                client_request_id="eval-key-1",
                source="system",
            )
            for _ in range(5)
        )
    )

    assert len(llm.requests) == 1  # exactly one LLM call
    replies: list[str] = []
    replays = 0
    for result in results:
        assert not isinstance(result, ChatUnavailable), result
        replies.append(result.reply.reply)
        if result.replay:
            replays += 1
    assert replies == ["Sounds great!"] * 5
    assert replays == 4  # one leader, four replays


async def test_concurrent_same_key_api_replay_headers(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    """Handler/API level: the same Idempotency-Key under concurrency."""
    app = create_app(make_settings(database_url=TEST_DATABASE_URL))
    llm = FakeLlmClient([VALID_REPLY] * 5)
    async with LifespanManager(app):
        app.state.llm_client = llm
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            async with session_scope(session_factory) as session:
                await reset_database(session)
                profile = await create_profile_row(session, telegram_id=9501)
                issued = await ApiTokenService(ApiTokenRepository(session)).issue(
                    profile.user_id
                )
                client.headers["Authorization"] = f"Bearer {issued.token}"

            created = await client.post("/api/v1/tutor/chat")
            assert created.status_code == 200
            conversation_id = created.json()["id"]

            responses = await asyncio.gather(
                *(
                    client.post(
                        f"/api/v1/tutor/chat/{conversation_id}/messages",
                        json={"text": "hi"},
                        headers={"Idempotency-Key": "api-key-1"},
                    )
                    for _ in range(5)
                )
            )

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200] * 5
    assert len(llm.requests) == 1
    replay_flags = [
        response.headers.get("Idempotent-Replay") == "true" for response in responses
    ]
    assert replay_flags.count(True) == 4  # one leader, four replays


# ---------------------------------------------------------------------------
# Close vs send: deterministic outcome, no half-closed state
# ---------------------------------------------------------------------------


async def test_close_wins_over_inflight_send(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    user_id, conversation_id = await prepare_chat_user(session_factory, 9502)
    llm = SlowLlmClient([VALID_REPLY], delay=1.0)
    service = ChatService(session_factory, llm, EVAL_SETTINGS)

    async def send() -> Any:
        return await service.send_message(
            user_id,
            conversation_id,
            "in flight message",
            client_request_id="close-race-1",
            source="system",
        )

    send_task = asyncio.create_task(send())
    await asyncio.sleep(0.15)  # the send holds the claim, LLM in flight
    closed = await service.close_chat(user_id, conversation_id)
    assert closed is True

    result = await send_task
    # The close deterministically wins: the send cannot save into a
    # closed dialog and no messages exist afterwards.
    if isinstance(result, ChatUnavailable) and result.reason not in (
        "claim_lost",
        "conversation_closed",
    ):
        async with session_scope(session_factory) as session:
            state = (
                await session.execute(
                    text(
                        "SELECT status, generation_started_at, generation_claim_id "
                        "FROM tutor_conversations WHERE id = :cid"
                    )
                ),
                {"cid": conversation_id},
            )[0].first()
        keys = (
            await session.execute(
                text("SELECT status, client_request_id FROM chat_idempotency_keys")
            )
        ).all()
        raise AssertionError(
            f"unexpected reason={result.reason} state={state} keys={keys}"
        )
    assert isinstance(result, ChatUnavailable)
    assert result.reason in ("claim_lost", "conversation_closed")
    assert await count_conversation_messages(session_factory, conversation_id) == 0

    async with session_scope(session_factory) as session:
        status = (
            await session.execute(
                select(TutorConversation.status).where(
                    TutorConversation.id == conversation_id
                )
            )
        ).scalar_one()
    assert status == "closed"


async def test_send_wins_then_close_succeeds(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    user_id, conversation_id = await prepare_chat_user(session_factory, 9503)
    llm = FakeLlmClient([VALID_REPLY])
    service = ChatService(session_factory, llm, EVAL_SETTINGS)

    sent = await service.send_message(
        user_id,
        conversation_id,
        "quick message",
        client_request_id="close-race-2",
        source="system",
    )
    assert not isinstance(sent, ChatUnavailable)
    closed = await service.close_chat(user_id, conversation_id)
    assert closed is True
    assert await count_conversation_messages(session_factory, conversation_id) == 2


# ---------------------------------------------------------------------------
# Claim fencing: two workers, the stale one loses
# ---------------------------------------------------------------------------


async def test_claim_lost_two_workers(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    from app.repositories.chat import TutorConversationRepository

    user_id, conversation_id = await prepare_chat_user(session_factory, 9504)
    llm = SlowLlmClient([VALID_REPLY], delay=1.0)
    service = ChatService(session_factory, llm, EVAL_SETTINGS)

    send_task = asyncio.create_task(
        service.send_message(
            user_id,
            conversation_id,
            "worker a message",
            client_request_id="claim-race-a",
            source="system",
        )
    )
    # Synchronize on worker A actually holding the claim (not on timing):
    # the steal must land between A's claim and its finalize.
    deadline = time.monotonic() + 10.0
    claimed = False
    while time.monotonic() < deadline:
        async with session_scope(session_factory) as session:
            held = await session.execute(
                text(
                    "SELECT generation_claim_id FROM tutor_conversations "
                    "WHERE id = :cid AND generation_claim_id IS NOT NULL"
                ),
                {"cid": conversation_id},
            )
            claimed = held.scalar_one_or_none() is not None
        if claimed:
            break
        await asyncio.sleep(0.02)
    assert claimed, "worker A never claimed"

    # Worker B steals the claim: A's fencing timestamp is deterministically
    # moved past the claim timeout, then B claims successfully.
    async with session_scope(session_factory) as session:
        await session.execute(
            text(
                "UPDATE tutor_conversations SET generation_started_at = "
                "now() - interval '3 seconds' WHERE id = :cid"
            ),
            {"cid": conversation_id},
        )
        from app.domain.srs import utc_now

        claim_b = await TutorConversationRepository(session).try_claim(
            user_id=user_id,
            conversation_id=conversation_id,
            claim_id=uuid.uuid4(),
            min_interval_seconds=0.0,
            claim_timeout_seconds=1.0,
            now=utc_now(),
        )
    assert claim_b == "claimed"

    result_a = await send_task
    assert isinstance(result_a, ChatUnavailable)
    assert result_a.reason == "claim_lost"  # B's takeover 409-equivalent
    assert len(llm.requests) == 1  # only worker A called the LLM


# ---------------------------------------------------------------------------
# TTS single-flight: one provider call per key (process + DB backstop)
# ---------------------------------------------------------------------------


class CountingProvider:
    def __init__(self, version: str = "tts-1") -> None:
        self.name = "eval-fake"
        self.version = version
        self.calls = 0

    async def synthesize(self, text: str, voice: str, accent: str) -> bytes:
        self.calls += 1
        await asyncio.sleep(0.05)  # widen the race window
        return f"mp3-{self.calls}".encode()


async def test_tts_single_flight_one_provider_call(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    async with session_scope(session_factory) as session:
        await reset_database(session)
        profile = await create_profile_row(session, telegram_id=9510)
        user_id = profile.user_id
    expression_id = await seed_tts_card(session_factory, user_id, "Single flight")
    provider = CountingProvider()
    service = TtsService(session_factory, provider, cache_dir="data/tts_audio_test")

    results = await asyncio.gather(
        *(
            service.get_or_synthesize(
                user_id=user_id, expression_id=expression_id, voice="alloy", accent="us"
            )
            for _ in range(2)
        )
    )

    assert provider.calls == 1  # single-flight: the follower waits for the leader
    for result in results:
        assert not isinstance(result, TtsUnavailable), result
        assert result.file_path.endswith(".mp3")


async def test_tts_db_backstop_deduplicates_cross_instances(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    """DB-level single-flight: the unique race has exactly one winner.

    Two processes racing a cold cache both synthesize and both insert;
    ``create_or_get`` turns the loser's INSERT into a re-read of the
    winner's row, so exactly one cache row (and file) exists.
    """
    from app.repositories import TtsAudioRepository

    async with session_scope(session_factory) as session:
        await reset_database(session)

    async with session_scope(session_factory) as session:
        row_a, created_a = await TtsAudioRepository(session).create_or_get(
            cache_key="k" * 64,
            text="phrase",
            provider="p1",
            provider_version="tts-1",
            voice="alloy",
            accent="us",
            file_path="/tmp/winner.mp3",
        )
        assert created_a is True

    async with session_scope(session_factory) as session:
        row_b, created_b = await TtsAudioRepository(session).create_or_get(
            cache_key="k" * 64,
            text="phrase",
            provider="p2",
            provider_version="tts-1",
            voice="alloy",
            accent="us",
            file_path="/tmp/loser.mp3",
        )
        assert created_b is False
        assert row_b.file_path == row_a.file_path == "/tmp/winner.mp3"
        assert row_b.provider == "p1"  # the winner's row serves both

    async with session_scope(session_factory) as session:
        rows = (
            await session.execute(select(func.count()).select_from(TtsAudio))
        ).scalar_one()
    assert rows == 1


# ---------------------------------------------------------------------------
# Retry policies: provider 500x2 -> success on the 3rd; outage -> graceful
# ---------------------------------------------------------------------------


async def test_llm_provider_recovers_on_third_attempt(
    session_factory: SessionFactory,
) -> None:
    from app.integrations.llm.client import build_llm_client
    from app.integrations.llm.recorder import LlmCallRecorder
    from app.integrations.llm.schemas import LlmMessage, LlmRequest

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"reply": "ok"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "model": "fake",
            },
        )

    settings = make_settings(
        database_url=TEST_DATABASE_URL,
        llm_enabled=True,
        llm_base_url="http://llm.test",
        llm_api_key="k",
        llm_model="fake",
        llm_retry_attempts=3,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = build_llm_client(
            settings,
            http_client,
            LlmCallRecorder(session_factory),
            session_factory=session_factory,
        )
        response = await client.complete(
            LlmRequest(messages=[LlmMessage(role="user", content="hi")])
        )
    assert calls["n"] == 3  # two failures, success on the third
    assert '"reply": "ok"' in response.content


async def test_chat_service_degrades_gracefully_on_llm_outage(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    from app.integrations.llm.exceptions import LlmTransportError

    user_id, conversation_id = await prepare_chat_user(session_factory, 9513)
    llm = FakeLlmClient(error=LlmTransportError("simulated outage"))
    service = ChatService(session_factory, llm, EVAL_SETTINGS)

    result = await service.send_message(
        user_id,
        conversation_id,
        "anything",
        client_request_id="outage-1",
        source="system",
    )
    assert isinstance(result, ChatUnavailable)
    assert result.reason == "llm_error"  # graceful degradation, no exception
    assert await count_conversation_messages(session_factory, conversation_id) == 0


async def test_tts_service_degrades_gracefully_on_outage(
    migrated_db: None, session_factory: SessionFactory
) -> None:
    from app.integrations.tts.exceptions import TtsProviderError

    class OutagedProvider:
        name = "broken"
        version = "tts-1"
        calls = 0

        async def synthesize(self, text: str, voice: str, accent: str) -> bytes:
            self.calls += 1
            raise TtsProviderError("simulated outage", status_code=500)

    async with session_scope(session_factory) as session:
        await reset_database(session)
        profile = await create_profile_row(session, telegram_id=9512)
        user_id = profile.user_id
    expression_id = await seed_tts_card(session_factory, user_id, "Outage phrase")

    provider = OutagedProvider()
    service = TtsService(session_factory, provider, cache_dir="data/tts_audio_test")
    result = await service.get_or_synthesize(
        user_id=user_id, expression_id=expression_id, voice="alloy", accent="us"
    )
    assert isinstance(result, TtsUnavailable)
    assert result.reason == "tts_error"  # graceful, no exception


# ---------------------------------------------------------------------------
# Load: 50 parallel sends — no 500s, the claim protects the dialog
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def load_client(migrated_db: None, session_factory: SessionFactory) -> Any:
    app = create_app(
        make_settings(
            database_url=TEST_DATABASE_URL,
            llm_chat_min_interval_seconds=3600.0,  # deterministic one-success window
            db_pool_size=60,
            db_max_overflow=60,
        )
    )
    llm = FakeLlmClient([VALID_REPLY] * 50)
    async with LifespanManager(app):
        app.state.llm_client = llm
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            client.llm = llm  # type: ignore[attr-defined]
            async with session_scope(session_factory) as session:
                await reset_database(session)
                profile = await create_profile_row(session, telegram_id=9520)
                issued = await ApiTokenService(ApiTokenRepository(session)).issue(
                    profile.user_id
                )
                client.headers["Authorization"] = f"Bearer {issued.token}"
            yield client


async def test_load_50_parallel_sends_no_500(
    load_client: AsyncClient,
) -> None:
    import time

    created = await load_client.post("/api/v1/tutor/chat")
    assert created.status_code == 200
    conversation_id = created.json()["id"]

    async def send(number: int) -> Any:
        return await load_client.post(
            f"/api/v1/tutor/chat/{conversation_id}/messages",
            json={"text": f"load {number}"},
            headers={"Idempotency-Key": f"load-{number:03d}"},
        )

    started = time.monotonic()
    responses = await asyncio.gather(*(send(number) for number in range(50)))
    elapsed = time.monotonic() - started

    statuses = [response.status_code for response in responses]
    bad = [(r.status_code, r.text[:300]) for r in responses if r.status_code >= 500]
    assert not bad, bad
    replay_headers = [
        response.headers.get("Idempotent-Replay") for response in responses
    ]
    if statuses.count(200) != 1:
        raise AssertionError(
            statuses,
            replay_headers,
            {
                "llm_calls": len(load_client.llm.requests),  # type: ignore[attr-defined]
                "messages": await session_factory_query_messages(TEST_DATABASE_URL),
            },
        )
    assert statuses.count(200) == 1  # one winner holds the claim
    # The other 49 are rejected deterministically with 4xx: 409 while the
    # leader's claim is held, 429 after it was released (the one-hour
    # rate window stays closed). The split depends on arrival timing;
    # the invariant "1 winner, the rest 4xx, zero 5xx" does not.
    assert statuses.count(409) + statuses.count(429) == 49

    # After the burst the rate limit is what blocks the next send.
    follow_up = await load_client.post(
        f"/api/v1/tutor/chat/{conversation_id}/messages",
        json={"text": "after burst"},
        headers={"Idempotency-Key": "load-after"},
    )
    assert follow_up.status_code == 429  # min_interval (3600s) still holds

    latencies = sorted(
        response.elapsed.total_seconds() * 1000 for response in responses
    )
    p50 = latencies[len(latencies) // 2]
    p95 = latencies[int(len(latencies) * 0.95)]
    print(  # T201 allowed in scripts; keep the smoke metrics visible
        f"load n=50: elapsed={elapsed:.2f}s p50={p50:.1f}ms p95={p95:.1f}ms"
    )
    assert elapsed < 60


async def session_factory_query_messages(db_url: str) -> int:
    from sqlalchemy import text as _text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    url = db_url.replace("postgresql://", "postgresql+asyncpg://")
    engine = create_async_engine(url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_scope(factory) as session:
        n: int = (
            await session.execute(_text("SELECT count(*) FROM tutor_messages"))
        ).scalar_one()
    await engine.dispose()
    return int(n)
