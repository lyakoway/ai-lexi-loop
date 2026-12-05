"""Unit tests for eval metric primitives and pricing (Stage 6.4.8)."""

import pytest

from app.eval.metrics import (
    cost_per_message_usd,
    delayed_recall_sync,
    percentile,
    safe_ratio,
)
from app.eval.pricing import cost_usd


def test_safe_ratio_handles_zero_denominator() -> None:
    assert safe_ratio(1, 0) is None
    assert safe_ratio(0, 0) is None
    assert safe_ratio(3, 6) == 0.5


def test_percentile_interpolates() -> None:
    assert percentile([], 0.5) is None
    assert percentile([10.0], 0.95) == 10.0
    values = [1.0, 2.0, 3.0, 4.0]
    assert percentile(values, 0.5) == 2.5
    assert percentile(values, 0.0) == 1.0
    assert percentile(values, 1.0) == 4.0
    p95 = percentile(list(range(1, 101)), 0.95)
    assert p95 == pytest.approx(95.05)


def test_cost_per_message_ignores_unknown_prices() -> None:
    assert cost_per_message_usd([]) is None
    assert cost_per_message_usd([None, None]) is None
    assert cost_per_message_usd([None, 0.5]) == 0.5


def test_cost_usd_uses_configured_prices() -> None:
    # gpt-4o-mini: 0.00015/1K input, 0.0006/1K output (1000 tokens each).
    cost = cost_usd("gpt-4o-mini", input_tokens=1000, output_tokens=1000)
    assert cost == pytest.approx(0.00015 + 0.0006)
    assert cost_usd("unknown-model", 1000, 1000) is None
    assert cost_usd(None, 1000, 1000) is None
    assert cost_usd("gpt-4o-mini", None, 1000) is None


def test_delayed_recall_sync_rule() -> None:
    events = [
        {"interval_before": 10, "answer": "remember"},
        {"interval_before": 10, "answer": "forgot"},
        {"interval_before": 2, "answer": "remember"},  # below horizon
        {"interval_before": 30, "answer": "remember"},
    ]
    ratio, considered = delayed_recall_sync(events, horizon_days=7)
    assert considered == 3
    assert ratio == pytest.approx(2 / 3)
    # No attempts at all → None (honest "no data").
    assert delayed_recall_sync([], horizon_days=7) == (None, 0)
