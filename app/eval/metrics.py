"""Metric primitives for the evaluation reports.

Every function returns ``None`` instead of NaN when a metric is not
computable (no data, zero denominator) — the report writer then renders
"n/a" and the JSON stays strictly valid (``allow_nan=False``).
"""

import json
import math
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.db.models import AnalyticsEvent, LlmCall, TtsCall
from app.db.session import SessionFactory, session_scope


def safe_ratio(numerator: int | float, denominator: int | float) -> float | None:
    """numerator/denominator, or ``None`` for a zero denominator."""
    if denominator == 0:
        return None
    return numerator / denominator


def percentile(values: list[float | int], q: float) -> float | None:
    """Linear-interpolated percentile of ``values`` (empty → None)."""
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def cost_per_message_usd(
    costs: list[float | None],
) -> float | None:
    """Mean cost per message; ``None`` when no message has a known price."""
    known = [cost for cost in costs if cost is not None]
    if not known:
        return None
    return sum(known) / len(known)


async def telemetry_latency_percentiles(
    session_factory: SessionFactory,
) -> dict[str, float | None]:
    """P50/P95 of recorded ``llm_calls`` and ``tts_calls`` latencies."""
    async with session_scope(session_factory) as session:
        llm_p50 = await session.execute(
            select(func.percentile_cont(0.5).within_group(LlmCall.latency_ms.desc()))
        )
        llm_p95 = await session.execute(
            select(func.percentile_cont(0.95).within_group(LlmCall.latency_ms.desc()))
        )
        tts_p50 = await session.execute(
            select(func.percentile_cont(0.5).within_group(TtsCall.latency_ms.desc()))
        )
        tts_p95 = await session.execute(
            select(func.percentile_cont(0.95).within_group(TtsCall.latency_ms.desc()))
        )
        return {
            "llm_calls_p50_ms": llm_p50.scalar_one(),
            "llm_calls_p95_ms": llm_p95.scalar_one(),
            "tts_calls_p50_ms": tts_p50.scalar_one(),
            "tts_calls_p95_ms": tts_p95.scalar_one(),
        }


def delayed_recall_sync(
    events: list[dict[str, object]], *, horizon_days: int
) -> tuple[float | None, int]:
    """Pure delayed-recall rule over (interval_before, answer) events.

    Returns the remembered share among attempts with
    ``interval_before >= horizon_days`` and how many attempts were
    considered; ``(None, 0)`` when there are no attempts yet.
    """
    considered = 0
    remembered = 0
    for payload in events:
        interval = payload.get("interval_before")
        if not isinstance(interval, (int, float)) or interval < horizon_days:
            continue
        considered += 1
        if payload.get("answer") == "remember":
            remembered += 1
    return safe_ratio(remembered, considered), considered


async def delayed_recall(
    session_factory: SessionFactory,
    *,
    horizon_days: int,
    event_name: str,
) -> tuple[float | None, int]:
    """Share of material recalled after at least ``horizon_days``.

    Computed from real review attempts: analytics events carry the
    interval the card had before the answer and the answer itself.
    With no attempts yet the metric is ``None`` with the attempt count —
    an honest "no data" instead of a made-up number.
    """
    async with session_scope(session_factory) as session:
        result = await session.execute(
            select(AnalyticsEvent.properties).where(
                AnalyticsEvent.event_name == event_name
            )
        )
        properties = list(result.scalars().all())
    return delayed_recall_sync(properties, horizon_days=horizon_days)


def dumps_json(payload: object) -> str:
    """Strict JSON: NaN/Infinity would be invalid and fail loudly."""
    return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)


def utc_timestamp() -> str:
    return datetime.now(UTC).isoformat()
