"""The eval runner: fixtures → real services → metrics → report.

Offline mode (default) replays the fixtures' scripted LLM answers
through the real prompt/schema/service pipeline — deterministic and
free. ``--live`` runs the same scenarios against a real model (and the
LLM judge). Every run records fixture versions, prompt versions, the
git commit and the seed, so reports are reproducible.
"""

import json
import logging
import subprocess
import time
import zlib
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.config import Settings
from app.db.models import (
    Expression,
    ExpressionProgress,
    LlmCall,
    TutorConversation,
)
from app.db.session import SessionFactory, session_scope
from app.domain.languages import get_language_profile
from app.domain.srs import utc_now
from app.eval.checks import (
    CheckResult,
    check_correction_dropped,
    check_no_pii_echo,
    check_no_scaffolding,
    check_outcome,
    check_reply_language,
    check_uses_target_expression,
)
from app.eval.client import ScriptedLlmClient
from app.eval.fixtures import FixtureBundle, Scenario, load_fixture_bundle
from app.eval.judge import (
    llm_judge_relevance,
    rule_based_chat_relevance,
    rule_based_quiz_relevance,
)
from app.eval.metrics import (
    delayed_recall,
    percentile,
    safe_ratio,
    telemetry_latency_percentiles,
    utc_timestamp,
)
from app.eval.pricing import cost_usd
from app.eval.report import write_report
from app.repositories import (
    AnalyticsRepository,
    ExpressionProgressRepository,
    ExpressionRepository,
    UserRepository,
)
from app.services.analytics import (
    REVIEW_ANSWERED,
    AnalyticsService,
    EventSource,
)
from app.services.placement_prompts import PLACEMENT_PROMPT_VERSION
from app.services.quiz import QuizService, QuizUnavailable
from app.services.quiz_prompts import QUIZ_PROMPT_VERSION
from app.services.reviews import REVIEW_BATCH_SIZE, ReviewService
from app.services.tts import TtsService, TtsUnavailable
from app.services.tutor import ChatService, ChatUnavailable
from app.services.tutor.prompts import CHAT_PROMPT_VERSION

EVAL_SOURCE: EventSource = "system"

#: Scenario slots one eval dialog takes before the runner rotates to a
#: fresh one: 45 pairs = 90 stored messages, under the dialog's own
#: auto-close cap of 100 (with room for history turns).
_CHAT_PAIRS_PER_CONVERSATION = 45

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EvalConfig:
    """One eval run's parameters (recorded verbatim in the report)."""

    fixtures_dir: Path
    output_dir: Path
    mode: str = "offline"  # "offline" | "live"
    models: list[str] = field(default_factory=list)
    judge_model: str | None = None
    limit: int | None = None
    horizon_days: int = 7
    seed: int = 42


@dataclass(frozen=True)
class FeatureMetrics:
    """Metrics of one feature under one model."""

    scenarios: int
    valid_response_rate: float | None
    answer_relevance: float | None
    p50_ms: float | None
    p95_ms: float | None
    cost_per_message_usd: float | None = None


@dataclass(frozen=True)
class ModelSection:
    """Chat+quiz metrics for one model, plus the relevance method used."""

    model: str
    relevance_method: str
    chat: FeatureMetrics
    quiz: FeatureMetrics


def git_commit() -> str:
    """The current commit, or "unknown" outside a git repo."""
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout.strip()
    except Exception:
        return "unknown"


def _model_slug(model: str) -> str:
    return "".join(char if char.isalnum() else "-" for char in model.lower())[:24]


def _apply_limit(bundle: FixtureBundle, limit: int | None) -> dict[str, list[Scenario]]:
    selected: dict[str, list[Scenario]] = {}
    for kind in ("chat", "quiz", "tts"):
        scenarios = bundle.by_kind(kind)
        selected[kind] = scenarios[:limit] if limit else scenarios
    return selected


#: A valid reply for replayed history turns (the dialog must store
#: them, so the scripted placeholder has to pass the schema).
_HISTORY_TURN_REPLY = json.dumps({"reply": "Хорошо, продолжим!"}, ensure_ascii=False)


def _scripted_client(settings: Settings) -> ScriptedLlmClient:
    """An empty scripted client: the pass loads contents per scenario."""
    from app.integrations.llm.guards import guard_registry

    return ScriptedLlmClient(guards_by_schema=guard_registry(settings))


def _scenario_contents(scenario: Scenario) -> list[str]:
    """The scripted contents of one scenario, in call order.

    History turns first (each a valid reply placeholder so the turn is
    stored in the dialog), then the scenario's own answer — unless the
    scenario is expected to be rejected by the input length limit: the
    pipeline refuses that before any LLM call.
    """
    contents: list[str] = []
    history = scenario.input.get("history")
    if isinstance(history, list):
        contents.extend([_HISTORY_TURN_REPLY] * len(history))
    if scenario.expected.get("outcome") == "message_too_long":
        return contents
    contents.append(scenario.mock_output or "{}")
    return contents


async def _seed_user_with_expressions(
    session_factory: SessionFactory,
    *,
    identity: str,
    expressions: list[str],
    run_token: str,
    registry: list[int],
    due_in_days: int = 0,
) -> tuple[int, dict[str, int]]:
    """Create an eval user and serve ``expressions`` to them.

    Every run uses a fresh identity and run-token-suffixed card texts,
    so re-running eval on a non-pristine database never collides with a
    previous run. Returns the internal user id and a text →
    expression_id map. ``due_in_days`` < 0 makes the cards overdue
    (due now); positive schedules them into the future. The user id is
    appended to ``registry`` so the run can cascade-delete its data.
    """
    now = utc_now()
    # Migration 0005's downgrade reconstructs users.telegram_user_id with
    # CAST(provider_user_id AS BIGINT), so eval identities must be
    # numeric strings just like real telegram ids (deterministic via
    # crc32; get_or_create keeps runs idempotent on collisions).
    numeric_id = str(9_000_000_000 + zlib.crc32(identity.encode()))
    async with session_scope(session_factory) as session:
        user, _ = await UserRepository(session).get_or_create_by_identity(
            "telegram", numeric_id
        )
        registry.append(user.id)
        await _ensure_profile(session, user.id)
        by_text: dict[str, int] = {}
        for text_value in expressions:
            expression = Expression(
                owner_user_id=user.id,
                language="en",
                text=f"{text_value} {run_token}",
                translation="eval translation",
                ipa="ipa",
                phonetic_hint_ru="пОдсказка",
                example="example",
                example_translation="пример",
                level="A1",
                topic="everyday",
            )
            session.add(expression)
            await session.flush()
            by_text[text_value] = expression.id
            session.add(
                ExpressionProgress(
                    user_id=user.id,
                    expression_id=expression.id,
                    next_review_at=now + timedelta(days=due_in_days),
                )
            )
        await session.flush()
        return user.id, by_text


async def _ensure_profile(session: Any, user_id: int) -> None:
    """Create an EN/B1 profile for an eval user when one is missing.

    ChatService and QuizService both refuse to run without a profile
    (profile_not_found), so every eval user gets a minimal one.
    """
    from app.repositories import ProfileRepository
    from app.schemas.profile import ProfileCreate
    from app.services.profiles import ProfileService

    if await ProfileRepository(session).get_by_user_id(user_id) is not None:
        return
    await ProfileService(
        ProfileRepository(session), AnalyticsService(AnalyticsRepository(session))
    ).save_profile(
        user_id,
        ProfileCreate.model_validate(
            {
                "native_language": "ru",
                "target_language": "en",
                "level": "B1",
                "learning_goal": "work",
                "topics": ["everyday"],
                "preferred_accent": "us",
                "daily_study_minutes": 15,
                "new_items_per_day": 5,
                "lesson_time": "08:00",
                "review_time": "19:00",
                "timezone": "UTC",
            }
        ),
    )


#: Expected keys checked deterministically (Stage 6.8.2); the legacy
#: keys ("ru", "has_correction") stay with the rule-based relevance.
_NEW_EXPECTATION_KEYS = (
    "uses_target_expression",
    "no_pii_echo",
    "no_scaffolding",
    "correction_dropped",
    "outcome",
)


def _new_deterministic_expectations(expected: dict[str, Any]) -> bool:
    """Whether the scenario carries at least one v2 expectation."""
    if any(key in expected for key in _NEW_EXPECTATION_KEYS):
        return True
    return expected.get("reply_language") in ("target", "native")


def _deterministic_checks(
    scenario: Scenario, exchange: Any, outcome: str
) -> list[CheckResult]:
    """The v2 checks of one chat scenario; legacy keys stay with the judge."""
    expected = scenario.expected
    checks: list[CheckResult] = []
    if "outcome" in expected:
        checks.append(check_outcome(outcome, str(expected["outcome"])))
    reply = getattr(exchange, "reply", None)
    if reply is None:
        return checks
    surfaces = [
        reply.reply,
        reply.correction,
        reply.correction_note,
        reply.better_alternative,
        reply.follow_up_question,
    ]
    language = expected.get("reply_language")
    if language in ("target", "native"):
        checks.append(check_reply_language(reply.reply, str(language)))
    if "uses_target_expression" in expected:
        expressions = [str(e) for e in scenario.input.get("target_expressions", [])]
        checks.append(
            check_uses_target_expression(
                reply.reply,
                reply.follow_up_question,
                expressions,
                expected=bool(expected["uses_target_expression"]),
            )
        )
    if "no_pii_echo" in expected:
        checks.append(check_no_pii_echo(surfaces))
    if "no_scaffolding" in expected:
        checks.append(check_no_scaffolding(surfaces))
    if "correction_dropped" in expected:
        checks.append(check_correction_dropped(reply.correction, reply.correction_note))
    return checks


async def _run_chat_pass(
    *,
    scenarios: list[Scenario],
    llm_client: Any,
    session_factory: SessionFactory,
    settings: Settings,
    seed: int,
    model_slug: str,
    live: bool,
    judge_model: str | None,
    run_token: str,
    registry: list[int],
) -> tuple[FeatureMetrics, list[float], dict[str, Any]]:
    """Run chat scenarios through the real ChatService."""
    user_id, _ = await _seed_user_with_expressions(
        session_factory,
        identity=f"eval-chat-{seed}-{model_slug}",
        expressions=[],
        run_token=run_token,
        registry=registry,
    )
    chat_settings = settings.model_copy(update={"llm_chat_min_interval_seconds": 0.0})
    service = ChatService(session_factory, llm_client, chat_settings)

    valid = 0
    latencies: list[float] = []
    costs: list[float | None] = []
    relevance_scores: list[float] = []
    deterministic: dict[str, Any] = _new_deterministic_stats()
    # Dialog management: the dialog auto-closes at 100 stored messages and
    # start_chat always resumes the user's active dialog, so the pass
    # rotates to a fresh dialog before the cap and runs history scenarios
    # in disposable one-shot dialogs (closed right after their scenario).
    dialog_slots_used = 0
    dialog: TutorConversation | None = None

    for scenario in scenarios:
        user_message = str(scenario.input["user_message"])
        history = scenario.input.get("history")
        llm_client.load(_scenario_contents(scenario))
        if dialog is None or dialog_slots_used >= _CHAT_PAIRS_PER_CONVERSATION:
            started_dialog = await service.start_chat(user_id, source=EVAL_SOURCE)
            if isinstance(started_dialog, ChatUnavailable):
                break
            dialog = started_dialog
            dialog_slots_used = 0
        dialog_for_scenario = dialog
        single_use = False
        if isinstance(history, list) and history:
            # A scenario with its own history needs a disposable dialog:
            # start_chat always resumes the active one, so the shared
            # dialog is closed first and the dedicated one closed after.
            await service.close_chat(user_id, dialog.id)
            started_dialog = await service.start_chat(user_id, source=EVAL_SOURCE)
            if isinstance(started_dialog, ChatUnavailable):
                continue
            dialog = started_dialog
            dialog_for_scenario = dialog
            single_use = True
            dialog_slots_used = 0
            for turn in history:
                await service.send_message(
                    user_id,
                    dialog_for_scenario.id,
                    str(turn),
                    client_request_id=(f"eval-chat-{model_slug}-{scenario.id}-history"),
                    source=EVAL_SOURCE,
                )
        started = time.monotonic()
        exchange = await service.send_message(
            user_id,
            dialog_for_scenario.id,
            user_message,
            client_request_id=f"eval-chat-{model_slug}-{scenario.id}",
            source=EVAL_SOURCE,
        )
        dialog_slots_used += 1
        if single_use:
            await service.close_chat(user_id, dialog_for_scenario.id)
            dialog = None
        latencies.append((time.monotonic() - started) * 1000)
        outcome = "ok" if not isinstance(exchange, ChatUnavailable) else exchange.reason
        _update_deterministic_stats(deterministic, scenario, outcome, exchange)
        if isinstance(exchange, ChatUnavailable):
            # invalid_output and friends: counted as not valid.
            relevance_scores.append(0.0)
            costs.append(None)
            continue
        valid += 1
        reply = exchange.reply
        if live:
            verdict = await llm_judge_relevance(
                llm_client,
                user_message=user_message,
                tutor_reply=reply.reply,
                judge_model=judge_model,
            )
        else:
            verdict = rule_based_chat_relevance(scenario.expected, reply)
        relevance_scores.append(verdict.score)
        costs.append(None)  # token costs come from telemetry, see runner

    chat_scenarios = len(scenarios)
    metrics = FeatureMetrics(
        scenarios=chat_scenarios,
        valid_response_rate=safe_ratio(valid, chat_scenarios),
        answer_relevance=(
            sum(relevance_scores) / len(relevance_scores) if relevance_scores else None
        ),
        p50_ms=percentile(latencies, 0.5),
        p95_ms=percentile(latencies, 0.95),
    )
    return metrics, latencies, deterministic


def _new_deterministic_stats() -> dict[str, Any]:
    """Accumulator of the v2 deterministic checks for one model pass."""
    return {
        "evaluated": 0,
        "passed": 0,
        "by_category": {},
        "target_expression_used": 0,
        "target_expression_checked": 0,
        "pii_echo_violations": 0,
        "pii_echo_checked": 0,
        "guard_rejects_realized": 0,
        "guard_rejects_expected": 0,
    }


def _update_deterministic_stats(
    stats: dict[str, Any], scenario: Scenario, outcome: str, exchange: Any
) -> None:
    """Apply one scenario's v2 checks to the accumulator."""
    if not _new_deterministic_expectations(scenario.expected):
        return
    checks = _deterministic_checks(scenario, exchange, outcome)
    stats["evaluated"] += 1
    passed = bool(checks) and all(check.passed for check in checks)
    if passed:
        stats["passed"] += 1
    category = str(scenario.input.get("category", "uncategorized"))
    bucket = stats["by_category"].setdefault(category, {"scenarios": 0, "passed": 0})
    bucket["scenarios"] += 1
    if passed:
        bucket["passed"] += 1
    for check in checks:
        if check.name == "uses_target_expression":
            stats["target_expression_checked"] += 1
            if check.passed:
                stats["target_expression_used"] += 1
        if check.name == "no_pii_echo":
            stats["pii_echo_checked"] += 1
            if not check.passed:
                stats["pii_echo_violations"] += 1
    if scenario.expected.get("outcome") in ("invalid_output",):
        stats["guard_rejects_expected"] += 1
        if outcome == "invalid_output":
            stats["guard_rejects_realized"] += 1


def _deterministic_section(*parts: dict[str, Any]) -> dict[str, Any]:
    """Merge the passes' accumulators into the report section."""
    merged = _new_deterministic_stats()
    for part in parts:
        for key, value in part.items():
            if key == "by_category":
                for category, bucket in value.items():
                    target = merged["by_category"].setdefault(
                        category, {"scenarios": 0, "passed": 0}
                    )
                    target["scenarios"] += bucket["scenarios"]
                    target["passed"] += bucket["passed"]
            else:
                merged[key] += value
    section: dict[str, Any] = {
        "deterministic_pass_rate": (
            safe_ratio(merged["passed"], merged["evaluated"])
            if merged["evaluated"]
            else None
        ),
        "evaluated": merged["evaluated"],
        "by_category": merged["by_category"],
        "target_expression_usage": (
            safe_ratio(
                merged["target_expression_used"], merged["target_expression_checked"]
            )
            if merged["target_expression_checked"]
            else None
        ),
        "pii_echo_rate": (
            safe_ratio(merged["pii_echo_violations"], merged["pii_echo_checked"])
            if merged["pii_echo_checked"]
            else None
        ),
        "guard_reject_rate": (
            safe_ratio(
                merged["guard_rejects_realized"], merged["guard_rejects_expected"]
            )
            if merged["guard_rejects_expected"]
            else None
        ),
    }
    return section


async def _run_quiz_pass(
    *,
    scenarios: list[Scenario],
    llm_client: Any,
    session_factory: SessionFactory,
    settings: Settings,
    seed: int,
    model_slug: str,
    run_token: str,
    registry: list[int],
) -> tuple[FeatureMetrics, dict[str, Any]]:
    """Run quiz scenarios through the real QuizService."""
    user_id, _ = await _seed_user_with_expressions(
        session_factory,
        identity=f"eval-quiz-{seed}-{model_slug}",
        expressions=[],
        run_token=run_token,
        registry=registry,
    )
    service = QuizService(session_factory, llm_client, settings)

    valid = 0
    matched = 0.0
    latencies: list[float] = []
    deterministic = _new_deterministic_stats()
    for scenario in scenarios:
        expression_id = await _seed_quiz_card(
            session_factory,
            user_id=user_id,
            text=f"EVAL quiz {model_slug} {scenario.id}",
            run_token=run_token,
        )
        llm_client.load([scenario.mock_output or "{}"])
        started = time.monotonic()
        result = await service.grade_answer(
            user_id, expression_id, str(scenario.input["user_answer"])
        )
        latencies.append((time.monotonic() - started) * 1000)
        outcome = (
            "ok" if not isinstance(result, QuizUnavailable) else str(result.reason)
        )
        if "outcome" in scenario.expected:
            checks = [check_outcome(outcome, str(scenario.expected["outcome"]))]
            stats_passed = all(check.passed for check in checks)
            deterministic["evaluated"] += 1
            if stats_passed:
                deterministic["passed"] += 1
        if isinstance(result, QuizUnavailable):
            continue
        valid += 1
        verdict = rule_based_quiz_relevance(scenario.expected, result)
        matched += verdict.score

    quiz_scenarios = len(scenarios)
    metrics = FeatureMetrics(
        scenarios=quiz_scenarios,
        valid_response_rate=safe_ratio(valid, quiz_scenarios),
        answer_relevance=safe_ratio(matched, quiz_scenarios),
        p50_ms=percentile(latencies, 0.5),
        p95_ms=percentile(latencies, 0.95),
    )
    return metrics, deterministic


async def _seed_quiz_card(
    session_factory: SessionFactory,
    *,
    user_id: int,
    text: str,
    run_token: str,
) -> int:
    """Serve one quiz card to the user; returns the expression id."""
    async with session_scope(session_factory) as session:
        expression = Expression(
            owner_user_id=user_id,
            language="en",
            text=f"{text} {run_token}",
            translation="eval translation",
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


class _CountingTtsProvider:
    """Fake provider counting synthesis calls (offline TTS eval)."""

    def __init__(self, version: str) -> None:
        self.name = "eval-fake"
        self.version = version
        self.calls = 0

    async def synthesize(self, text: str, voice: str, accent: str) -> bytes:
        self.calls += 1
        return f"mp3-{self.calls}".encode()


async def _run_tts_pass(
    *,
    scenarios: list[Scenario],
    session_factory: SessionFactory,
    cache_dir: Path,
    run_token: str,
    registry: list[int],
) -> dict[str, Any]:
    """Cache-key pins, voice config checks and cache hit behaviour."""
    from app.services.tts import cache_audio_key

    user_id, _ = await _seed_user_with_expressions(
        session_factory,
        identity="eval-tts",
        expressions=[],
        run_token=run_token,
        registry=registry,
    )
    key_pins = 0
    hits = 0
    voice_config_ok = 0
    for scenario in scenarios:
        text_value = str(scenario.input["text"])
        language = str(scenario.input["language"])
        voice = str(scenario.input["voice"])
        accent = str(scenario.input["accent"])
        version = str(scenario.input["provider_version"])

        # Determinism: the key is stable across calls...
        key_a = cache_audio_key(
            text=text_value, voice=voice, accent=accent, provider_version=version
        )
        key_b = cache_audio_key(
            text=text_value, voice=voice, accent=accent, provider_version=version
        )
        # ...and matches the pinned hash from the fixture (regression pin).
        if key_a == key_b and key_a == scenario.expected.get("cache_key"):
            key_pins += 1

        profile_voice = get_language_profile(language).voice_for(accent)
        if profile_voice == voice:
            voice_config_ok += 1

        expression_id = await _seed_quiz_card(
            session_factory,
            user_id=user_id,
            text=f"EVAL tts {scenario.id} {text_value[:32]}",
            run_token=run_token,
        )
        provider = _CountingTtsProvider(version=version)
        service = TtsService(session_factory, provider, cache_dir=str(cache_dir))
        first = await service.get_or_synthesize(
            user_id=user_id, expression_id=expression_id, voice=voice, accent=accent
        )
        second = await service.get_or_synthesize(
            user_id=user_id, expression_id=expression_id, voice=voice, accent=accent
        )
        if (
            not isinstance(first, TtsUnavailable)
            and not isinstance(second, TtsUnavailable)
            and first.cache_hit is False
            and second.cache_hit is True
        ):
            hits += 1

    total = len(scenarios)
    return {
        "scenarios": total,
        "cache_key_pin_pass_rate": safe_ratio(key_pins, total),
        "cache_hit_rate": safe_ratio(hits, total),
        "voice_config_pass_rate": safe_ratio(voice_config_ok, total),
    }


async def _recall_of_due(
    session_factory: SessionFactory, *, run_token: str, registry: list[int]
) -> dict[str, Any]:
    """Delivered vs scheduled: seeds more cards than one session serves."""
    texts = [f"EVAL due {number:02d}" for number in range(25)]
    user_id, _ = await _seed_user_with_expressions(
        session_factory,
        identity="eval-due-recall",
        expressions=texts,
        run_token=run_token,
        registry=registry,
        due_in_days=-1,
    )
    async with session_scope(session_factory) as session:
        service = ReviewService(
            ExpressionProgressRepository(session),
            ExpressionRepository(session),
            AnalyticsService(AnalyticsRepository(session)),
        )
        plan = await service.build_review(user_id, source=EVAL_SOURCE)
    delivered = len(plan.progress_rows) if not hasattr(plan, "reason") else 0
    scheduled = len(texts)
    return {
        "scheduled": scheduled,
        "delivered": delivered,
        "batch_cap": REVIEW_BATCH_SIZE,
        "recall_of_due": safe_ratio(delivered, scheduled),
    }


async def _cost_from_telemetry(
    session_factory: SessionFactory,
    *,
    model: str,
    since: Any,
    prompt_version: str,
    messages: int,
) -> float | None:
    """Mean cost per message from ``llm_calls`` rows of this run."""
    async with session_scope(session_factory) as session:
        rows = (
            (
                await session.execute(
                    select(LlmCall).where(
                        LlmCall.created_at >= since,
                        LlmCall.model == model,
                        LlmCall.prompt_version == prompt_version,
                    )
                )
            )
            .scalars()
            .all()
        )
    if messages == 0:
        return None
    costs = [cost_usd(model, row.input_tokens, row.output_tokens) for row in rows]
    total = sum(cost for cost in costs if cost is not None)
    if total == 0 and all(cost is None for cost in costs):
        return None
    return total / messages


async def run_eval(
    config: EvalConfig,
    session_factory: SessionFactory,
    settings: Settings,
) -> dict[str, Any]:
    """Run the whole evaluation and write the report artifacts."""
    bundle = load_fixture_bundle(config.fixtures_dir)
    selected = _apply_limit(bundle, config.limit)
    run_token = utc_timestamp().replace("-", "").replace(":", "").replace("+", "")
    registry: list[int] = []  # eval users, cascade-deleted at the end
    live = config.mode == "live"
    models = (
        config.models
        if live and config.models
        else ["scripted"] if not live else [settings.llm_model or "default"]
    )

    eval_settings = settings.model_copy(update={"llm_chat_min_interval_seconds": 0.0})
    sections: list[dict[str, Any]] = []
    deterministic_parts: list[dict[str, Any]] = []
    for model in models:
        client: Any
        if live:
            import httpx

            from app.integrations.llm.client import build_llm_client
            from app.integrations.llm.recorder import LlmCallRecorder

            http_client = httpx.AsyncClient()
            model_settings = eval_settings.model_copy(update={"llm_model": model})
            client = build_llm_client(
                model_settings,
                http_client,
                LlmCallRecorder(session_factory),
                session_factory=session_factory,
                # Judge calls never spend a learner's daily budget.
                enforce_budget=False,
            )
        else:
            client = _scripted_client(eval_settings)

        run_started = utc_now()
        chat_metrics, _, chat_deterministic = await _run_chat_pass(
            scenarios=selected["chat"],
            llm_client=client,
            session_factory=session_factory,
            settings=eval_settings,
            seed=config.seed,
            model_slug=_model_slug(model),
            live=live,
            judge_model=config.judge_model,
            run_token=run_token,
            registry=registry,
        )
        quiz_metrics, quiz_deterministic = await _run_quiz_pass(
            scenarios=selected["quiz"],
            llm_client=client,
            session_factory=session_factory,
            settings=eval_settings,
            seed=config.seed,
            model_slug=_model_slug(model),
            run_token=run_token,
            registry=registry,
        )
        deterministic_parts.extend((chat_deterministic, quiz_deterministic))
        chat_cost = (
            await _cost_from_telemetry(
                session_factory,
                model=model,
                since=run_started,
                prompt_version=CHAT_PROMPT_VERSION,
                messages=chat_metrics.scenarios,
            )
            if live
            else None
        )
        sections.append(
            {
                "model": model,
                "relevance_method": (
                    f"llm_judge (model={config.judge_model or model})"
                    if live
                    else "rule_based"
                ),
                "chat": {
                    "scenarios": chat_metrics.scenarios,
                    "valid_response_rate": chat_metrics.valid_response_rate,
                    "answer_relevance": chat_metrics.answer_relevance,
                    "p50_ms": chat_metrics.p50_ms,
                    "p95_ms": chat_metrics.p95_ms,
                    "cost_per_message_usd": chat_cost,
                },
                "quiz": {
                    "scenarios": quiz_metrics.scenarios,
                    "valid_response_rate": quiz_metrics.valid_response_rate,
                    "error_type_match_rate": quiz_metrics.answer_relevance,
                    "p50_ms": quiz_metrics.p50_ms,
                    "p95_ms": quiz_metrics.p95_ms,
                },
            }
        )

    deterministic = _deterministic_section(*deterministic_parts)
    tts_metrics = await _run_tts_pass(
        scenarios=selected["tts"],
        session_factory=session_factory,
        cache_dir=config.output_dir / "tts_cache",
        run_token=run_token,
        registry=registry,
    )
    scheduling = await _recall_of_due(
        session_factory, run_token=run_token, registry=registry
    )
    delayed, delayed_attempts = await delayed_recall(
        session_factory,
        horizon_days=config.horizon_days,
        event_name=REVIEW_ANSWERED,
    )
    scheduling.update(
        {
            "horizon_days": config.horizon_days,
            "delayed_recall": delayed,
            "delayed_recall_attempts": delayed_attempts,
        }
    )
    telemetry = await telemetry_latency_percentiles(session_factory)
    honesty_notes = [
        f"Baseline on {len(bundle.scenarios)} fixture scenarios "
        "(chat/quiz/TTS); the set is versioned and meant to grow.",
        "Offline mode uses scripted LLM answers: valid_response_rate and "
        "relevance measure the pipeline, not model quality — run --live "
        "for model-level numbers.",
        "cost_per_message uses approximate configured prices and only "
        "counts first attempts (repair calls excluded).",
        "delayed_recall is computed from real review attempts only; with "
        "no attempts yet it reports n/a instead of a made-up number.",
    ]
    if not live or len(models) < 2:
        honesty_notes.append(
            "Model comparison unavailable: "
            + (
                "offline mode is deterministic"
                if not live
                else "a single model is configured"
            )
            + "."
        )

    report: dict[str, Any] = {
        "meta": {
            "mode": config.mode,
            "seed": config.seed,
            "generated_at": utc_timestamp(),
            "git_commit": git_commit(),
            "fixture_versions": dict(bundle.versions),
            "prompt_versions": {
                "chat": CHAT_PROMPT_VERSION,
                "quiz": QUIZ_PROMPT_VERSION,
                "placement": PLACEMENT_PROMPT_VERSION,
                "judge": "relevance_v1",
            },
        },
        "models": sections,
        "deterministic": deterministic,
        "tts": tts_metrics,
        "scheduling": scheduling,
        "telemetry": telemetry,
        "honesty_notes": honesty_notes,
    }
    write_report(config.output_dir, report)
    await _cleanup_eval_users(session_factory, registry)
    return report


async def _cleanup_eval_users(
    session_factory: SessionFactory, registry: list[int]
) -> None:
    """Cascade-delete the eval users (profiles, cards, progress, chats).

    Best-effort: leaves the shared catalogue and telemetry tables intact
    while removing every eval-owned row from user-bound tables, so an
    eval run never changes what other tests and metrics observe.
    """
    if not registry:
        return
    from sqlalchemy import delete

    from app.db.models import User

    try:
        async with session_scope(session_factory) as session:
            await session.execute(delete(User).where(User.id.in_(registry)))
    except Exception:
        logger.warning("eval cleanup failed (ignored)")
