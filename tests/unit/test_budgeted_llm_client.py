"""Unit tests of the budget layer (Stage 6.6.1).

Fake inner client + fake usage repository: the checks, the refusal
reasons, the pass-through for subject-less calls and the best-effort
nature of the accumulation. No database, no network.
"""

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.core import metrics
from app.core.config import Settings
from app.integrations.llm import budget as budget_module
from app.integrations.llm.budget import BudgetedLlmClient
from app.integrations.llm.exceptions import (
    LlmBudgetExceeded,
    LlmTransportError,
)
from app.integrations.llm.schemas import LlmMessage, LlmRequest, LlmResponse
from app.repositories.llm_usage import LlmUsageSnapshot
from tests.conftest import make_settings


def make_request(subject: int | None = 1) -> LlmRequest:
    return LlmRequest(
        messages=[LlmMessage(role="user", content="hi")],
        prompt_version="test_v1",
        subject_user_id=subject,
    )


def make_response(model: str = "gpt-4o-mini") -> LlmResponse:
    from app.integrations.llm.schemas import LlmUsage

    return LlmResponse(
        content="ok",
        model=model,
        provider="fake",
        usage=LlmUsage(input_tokens=1000, output_tokens=1000, total_tokens=2000),
    )


def make_budget_settings(**overrides: Any) -> Settings:
    limits = {
        "llm_daily_call_limit": 300,
        "llm_daily_token_limit": 400_000,
        "llm_daily_cost_limit_usd": 1.0,
        "llm_global_daily_call_limit": 3000,
    }
    limits.update(overrides)
    return make_settings(**limits)


class FakeUsageRepo:
    """A repository stub with one configurable knob per check."""

    def __init__(self) -> None:
        self.snapshot = LlmUsageSnapshot()
        self.globally = 0
        self.reserve_result = True
        self.reserve_limit: int | None = None
        self.added: list[dict[str, Any]] = []
        self.touched = False

    async def spent_today(self, user_id: int, day: Any) -> LlmUsageSnapshot:
        self.touched = True
        return self.snapshot

    async def spent_globally(self, day: Any) -> int:
        self.touched = True
        return self.globally

    async def try_reserve(self, user_id: int, day: Any, *, limit: int) -> bool:
        self.touched = True
        self.reserve_limit = limit
        return self.reserve_result

    async def add_usage(self, user_id: int, day: Any, **kwargs: Any) -> None:
        self.touched = True
        self.added.append(kwargs)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeUsageRepo, AsyncMock]:
    """A budgeted client over a fake repo and a fake inner client."""
    repo = FakeUsageRepo()
    monkeypatch.setattr(budget_module, "LlmUsageRepository", lambda session: repo)

    @asynccontextmanager
    async def fake_scope(factory: Any) -> Any:
        yield None

    monkeypatch.setattr(budget_module, "session_scope", fake_scope)
    inner = AsyncMock()
    inner.complete.return_value = make_response()
    metrics.reset_counters()
    return repo, inner


def make_client(inner: AsyncMock, settings: Settings) -> BudgetedLlmClient:
    return BudgetedLlmClient(inner, session_factory=AsyncMock(), settings=settings)


async def test_no_subject_passes_without_touching_the_budget(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    response = await make_client(inner, make_budget_settings()).complete(
        make_request(subject=None)
    )

    assert response.content == "ok"
    assert repo.touched is False


async def test_token_limit_refuses_before_the_provider(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    repo.snapshot = LlmUsageSnapshot(input_tokens=60_000, output_tokens=40_000)

    with pytest.raises(LlmBudgetExceeded) as error:
        await make_client(
            inner, make_budget_settings(llm_daily_token_limit=100_000)
        ).complete(make_request())

    assert error.value.reason == "token_limit"
    inner.complete.assert_not_awaited()
    assert metrics.get_counters()["llm_budget_rejections_total"] == 1


async def test_cost_limit_refuses_priced_spend(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    repo.snapshot = LlmUsageSnapshot(estimated_cost=1.0)

    with pytest.raises(LlmBudgetExceeded) as error:
        await make_client(
            inner, make_budget_settings(llm_daily_cost_limit_usd=1.0)
        ).complete(make_request())

    assert error.value.reason == "cost_limit"
    inner.complete.assert_not_awaited()


async def test_global_call_limit_refuses_everyone(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    repo.globally = 3000

    with pytest.raises(LlmBudgetExceeded) as error:
        await make_client(
            inner, make_budget_settings(llm_global_daily_call_limit=3000)
        ).complete(make_request())

    assert error.value.reason == "global_call_limit"
    inner.complete.assert_not_awaited()


async def test_call_limit_refuses_the_fifty_first_call(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    repo.reserve_result = False

    with pytest.raises(LlmBudgetExceeded) as error:
        await make_client(
            inner, make_budget_settings(llm_daily_call_limit=50)
        ).complete(make_request())

    assert error.value.reason == "call_limit"
    assert repo.reserve_limit == 50
    inner.complete.assert_not_awaited()


async def test_success_accumulates_priced_usage(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    inner.complete.return_value = make_response(model="gpt-4o-mini")

    response = await make_client(inner, make_budget_settings()).complete(make_request())

    assert response.content == "ok"
    assert len(repo.added) == 1
    assert repo.added[0]["input_tokens"] == 1000
    assert repo.added[0]["output_tokens"] == 1000
    # 1000 in + 1000 out on gpt-4o-mini: priced, not None.
    assert repo.added[0]["cost"] == pytest.approx(
        (1000 * 0.00015 + 1000 * 0.0006) / 1000
    )


async def test_success_of_an_unpriced_model_accumulates_no_cost(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    inner.complete.return_value = make_response(model="totally-unknown-model")

    await make_client(inner, make_budget_settings()).complete(make_request())

    assert repo.added[0]["cost"] is None


async def test_inner_failure_propagates_without_accumulation(
    wired: tuple[FakeUsageRepo, AsyncMock],
) -> None:
    repo, inner = wired
    inner.complete.side_effect = LlmTransportError("provider down")

    with pytest.raises(LlmTransportError):
        await make_client(inner, make_budget_settings()).complete(make_request())

    assert repo.added == []


async def test_accumulation_failure_keeps_the_answer(
    wired: tuple[FakeUsageRepo, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, inner = wired

    async def broken_add_usage(user_id: int, day: Any, **kwargs: Any) -> None:
        raise RuntimeError("db gone")

    monkeypatch.setattr(repo, "add_usage", broken_add_usage)

    response = await make_client(inner, make_budget_settings()).complete(make_request())

    assert response.content == "ok"
