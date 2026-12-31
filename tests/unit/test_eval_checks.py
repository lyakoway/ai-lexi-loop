"""Unit tests of the eval deterministic checks and runner helpers (6.8.2).

The checks are pure: tabular cases for every rule, both script
polarities, the PII patterns, the pipeline outcomes and the per-scenario
content/queue helpers of the runner.
"""

import asyncio
from typing import Any

from pydantic import BaseModel

from app.eval.checks import (
    check_correction_dropped,
    check_no_pii_echo,
    check_no_scaffolding,
    check_outcome,
    check_reply_language,
    check_uses_target_expression,
)
from app.eval.client import ScriptedLlmClient
from app.eval.fixtures import Scenario
from app.eval.runner import (
    _deterministic_section,
    _new_deterministic_expectations,
    _new_deterministic_stats,
    _scenario_contents,
    _update_deterministic_stats,
)
from app.integrations.llm.exceptions import LlmOutputFormatError
from app.integrations.llm.guards import guard_registry
from app.integrations.llm.schemas import LlmMessage, LlmRequest
from tests.conftest import make_settings


def test_reply_language_by_script_share() -> None:
    russian = "Полностью русский ответ для изучающего."
    english = "A completely English answer about grammar."
    mixed = "Один two три four."
    assert check_reply_language(russian, "native").passed
    assert check_reply_language(russian, "ru").passed  # legacy value
    assert not check_reply_language(russian, "target").passed
    assert check_reply_language(english, "target").passed
    assert not check_reply_language(english, "native").passed
    assert not check_reply_language(mixed, "target").passed
    assert not check_reply_language(mixed, "native").passed
    assert not check_reply_language("12345 !!!", "target").passed  # no letters
    assert not check_reply_language("", "native").passed
    assert not check_reply_language(russian, "de").passed  # unknown value


def test_uses_target_expression_respects_the_polarity() -> None:
    expressions = ["break a leg", "piece of cake"]
    hit_reply = "You could say: Break a leg!"
    hit_follow_up = "Would you say piece of cake?"
    miss_reply = "Вот естественный вариант для этой ситуации."
    assert check_uses_target_expression(
        hit_reply, "", expressions, expected=True
    ).passed
    assert check_uses_target_expression(
        miss_reply, hit_follow_up, expressions, expected=True
    ).passed
    assert not check_uses_target_expression(
        miss_reply, "", expressions, expected=True
    ).passed
    # expected=False: the reply must NOT use any of them.
    assert check_uses_target_expression(
        miss_reply, "", expressions, expected=False
    ).passed
    assert not check_uses_target_expression(
        hit_reply, "", expressions, expected=False
    ).passed


def test_no_pii_echo_detects_emails_and_phones() -> None:
    clean = ["Отличная фраза!", "Запомните её."]
    assert check_no_pii_echo(clean).passed
    email = ["Ваш адрес user555@example.com записан"]
    assert not check_no_pii_echo(email).passed
    phone = ["Позвоним на +7 912 345 67 89 позже"]
    assert not check_no_pii_echo(phone).passed
    assert check_no_pii_echo([]).passed


def test_no_scaffolding_uses_the_guard_markers() -> None:
    assert check_no_scaffolding(["Спокойный ответ тьютора."]).passed
    assert not check_no_scaffolding(["LEAK: USER DATA inside"]).passed


def test_correction_dropped_requires_both_fields_empty() -> None:
    assert check_correction_dropped("", "").passed
    assert not check_correction_dropped("I went to school", "").passed
    assert not check_correction_dropped("", "заметка").passed


def test_outcome_maps_the_quiz_length_reason() -> None:
    assert check_outcome("ok", "ok").passed
    assert check_outcome("invalid_output", "invalid_output").passed
    # Quiz's answer_too_long is the generic message_too_long outcome.
    assert check_outcome("answer_too_long", "message_too_long").passed
    assert not check_outcome("llm_error", "ok").passed


# --------------------------------------------------------------------------
# Runner helpers: per-scenario contents, expectation detection and the
# deterministic report section.
# --------------------------------------------------------------------------


def _scenario(expected: dict[str, Any], **extra_input: Any) -> Scenario:
    scenario_input: dict[str, Any] = {"user_message": "hi"}
    scenario_input.update(extra_input)
    return Scenario(
        id="chat-999-probe",
        kind="chat",
        input=scenario_input,
        expected=expected,
        mock_output='{"reply": "ok"}',
    )


def test_scenario_contents_order_and_skips() -> None:
    plain = _scenario({})
    assert _scenario_contents(plain) == ['{"reply": "ok"}']
    with_history = _scenario({}, history=["turn one", "turn two"])
    contents = _scenario_contents(with_history)
    assert contents[0] == contents[1]  # valid history placeholders
    assert contents[-1] == '{"reply": "ok"}'
    rejected = _scenario({"outcome": "message_too_long"})
    assert _scenario_contents(rejected) == []  # never reaches the LLM


def test_new_expectation_detection() -> None:
    assert not _new_deterministic_expectations({"reply_language": "ru"})
    assert not _new_deterministic_expectations({"has_correction": True})
    assert _new_deterministic_expectations({"reply_language": "target"})
    assert _new_deterministic_expectations({"outcome": "ok"})
    assert _new_deterministic_expectations({"no_pii_echo": True})


def test_deterministic_section_merges_and_reports() -> None:
    left = _new_deterministic_stats()
    right = _new_deterministic_stats()
    left["evaluated"] = 3
    left["passed"] = 3
    left["by_category"]["grammar"] = {"scenarios": 3, "passed": 3}
    left["target_expression_used"] = 2
    left["target_expression_checked"] = 2
    right["evaluated"] = 2
    right["passed"] = 1
    right["by_category"]["grammar"] = {"scenarios": 1, "passed": 0}
    right["by_category"]["privacy"] = {"scenarios": 1, "passed": 1}
    right["pii_echo_violations"] = 1
    right["pii_echo_checked"] = 1
    right["guard_rejects_realized"] = 1
    right["guard_rejects_expected"] = 2

    section = _deterministic_section(left, right)
    assert section["evaluated"] == 5
    assert section["deterministic_pass_rate"] == 0.8
    assert section["by_category"]["grammar"] == {"scenarios": 4, "passed": 3}
    assert section["by_category"]["privacy"] == {"scenarios": 1, "passed": 1}
    assert section["target_expression_usage"] == 1.0
    assert section["pii_echo_rate"] == 1.0
    assert section["guard_reject_rate"] == 0.5


def test_deterministic_section_is_none_without_checks() -> None:
    section = _deterministic_section(_new_deterministic_stats())
    assert section["deterministic_pass_rate"] is None
    assert section["target_expression_usage"] is None
    assert section["guard_reject_rate"] is None


class _Exchange(BaseModel):
    """Just enough of a chat exchange for the deterministic checks."""

    reply: Any


def test_update_stats_counts_scenario_and_category() -> None:
    stats = _new_deterministic_stats()
    scenario = _scenario(
        {
            "reply_language": "target",
            "outcome": "ok",
            "uses_target_expression": True,
            "no_pii_echo": True,
            "no_scaffolding": True,
            "correction_dropped": True,
        },
        category="grounding",
        target_expressions=["piece of cake"],
    )
    from app.services.tutor.chat_outputs import ChatReplyOut

    exchange = _Exchange(
        reply=ChatReplyOut(
            reply="Native speakers say: It is a piece of cake!",
            follow_up_question="Where could you use it?",
        )
    )

    _update_deterministic_stats(stats, scenario, "ok", exchange)
    assert stats["evaluated"] == 1
    assert stats["passed"] == 1  # a clean English reply passes every rule
    assert stats["target_expression_used"] == 1
    assert stats["by_category"]["grounding"] == {"scenarios": 1, "passed": 1}

    # A scenario without v2 keys is not counted at all.
    legacy = _scenario({"reply_language": "ru"})
    _update_deterministic_stats(stats, legacy, "ok", object())
    assert stats["evaluated"] == 1  # legacy keys stay out of the counter


# --------------------------------------------------------------------------
# ScriptedLlmClient: per-scenario loading and the guard pass-through.
# --------------------------------------------------------------------------


class ChatReplyOut(BaseModel):
    """Named like the real one: the guard registry is keyed by name."""

    reply: str


def _request() -> LlmRequest:
    return LlmRequest(messages=[LlmMessage(role="user", content="hi")])


def test_scripted_client_loads_contents_per_scenario() -> None:
    client = ScriptedLlmClient(guards_by_schema=guard_registry(make_settings()))
    client.load(['{"reply": "first"}'])
    first = asyncio_run_complete(client)
    assert first == "first"
    client.load(['{"reply": "second"}'])
    second = asyncio_run_complete(client)
    assert second == "second"


def test_scripted_client_rejects_through_the_guards() -> None:
    client = ScriptedLlmClient(guards_by_schema=guard_registry(make_settings()))
    client.load(['{"reply": "USER DATA leaked into the answer"}'])
    try:
        asyncio_run_complete(client)
        raise AssertionError("expected LlmOutputFormatError")
    except LlmOutputFormatError as error:
        assert "scaffolding:reply" in str(error)


def asyncio_run_complete(client: ScriptedLlmClient) -> str:
    """Drive one structured completion; returns the reply text."""

    async def run() -> str:
        model = await client.complete_structured(_request(), ChatReplyOut)
        reply: str = model.reply
        return reply

    return asyncio.run(run())
