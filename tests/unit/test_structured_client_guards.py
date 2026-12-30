"""StructuredClient with guardrails: the repair loop (Stage 6.7.1).

A scripted inner client: guard violation on the first answer feeds its
rule names (never the text) into the single repair call; a second
violation fails the request; a clean answer never triggers a repair.
"""

from unittest.mock import AsyncMock

from pydantic import BaseModel

from app.core import metrics
from app.integrations.llm.client import StructuredClient
from app.integrations.llm.exceptions import LlmOutputFormatError
from app.integrations.llm.schemas import LlmRequest, LlmResponse
from tests.conftest import make_settings


# Named like the real one: the registry is keyed by the schema name.
class ChatReplyOut(BaseModel):
    reply: str
    correction: str = ""


def make_response(content: str) -> LlmResponse:
    return LlmResponse(content=content, model="test-model", provider="fake")


def make_inner(contents: list[str]) -> AsyncMock:
    inner = AsyncMock()
    inner.complete.side_effect = [make_response(content) for content in contents]
    return inner


def make_request() -> LlmRequest:
    return LlmRequest(messages=[], prompt_version="chat_v1")


CLEAN = '{"reply": "Sounds good! Where are you going?", "correction": ""}'
VIOLATED = '{"reply": "Oops, USER DATA leaked into the answer", "correction": ""}'


async def test_violation_triggers_one_repair_and_passes() -> None:
    inner = make_inner([VIOLATED, CLEAN])
    client = StructuredClient(inner=inner, settings=make_settings())
    metrics.reset_counters()

    result = await client.complete_structured(make_request(), ChatReplyOut)

    assert result.reply == "Sounds good! Where are you going?"
    assert inner.complete.await_count == 2
    repair_request = inner.complete.await_args_list[1].args[0]
    repair_instruction = repair_request.messages[-1].content
    assert "scaffolding:reply" in repair_instruction
    assert "USER DATA" not in repair_instruction  # rule names, not the text
    assert repair_request.prompt_version == "chat_v1+repair"
    assert repair_request.subject_user_id is None
    counters = metrics.get_counters()
    assert counters["llm_guard_violations_total"] == 1
    assert counters["llm_guard_sanitizes_total"] == 1


async def test_violations_on_both_attempts_fail_the_request() -> None:
    inner = make_inner([VIOLATED, VIOLATED])
    client = StructuredClient(inner=inner, settings=make_settings())
    metrics.reset_counters()

    try:
        await client.complete_structured(make_request(), ChatReplyOut)
        raise AssertionError("expected LlmOutputFormatError")
    except LlmOutputFormatError as error:
        assert "failed guardrails: scaffolding:reply" in str(error)
    assert inner.complete.await_count == 2  # exactly one repair, no more
    assert metrics.get_counters()["llm_guard_violations_total"] == 2
    assert "llm_guard_sanitizes_total" not in metrics.get_counters()


async def test_clean_answer_skips_the_repair() -> None:
    inner = make_inner([CLEAN])
    client = StructuredClient(inner=inner, settings=make_settings())
    metrics.reset_counters()

    result = await client.complete_structured(make_request(), ChatReplyOut)

    assert result.reply.startswith("Sounds good!")
    inner.complete.assert_awaited_once()
    assert metrics.get_counters() == {}


async def test_parse_failure_keeps_its_plain_repair_path() -> None:
    inner = make_inner(["not json at all", CLEAN])
    client = StructuredClient(inner=inner, settings=make_settings())

    result = await client.complete_structured(make_request(), ChatReplyOut)

    assert result.reply.startswith("Sounds good!")
    repair_instruction = inner.complete.await_args_list[1].args[0].messages[-1].content
    assert "violated these rules" not in repair_instruction


async def test_native_script_guard_follows_the_flag() -> None:
    russian = '{"reply": "Полностью русский ответ без латыни вовсе", "correction": ""}'
    # Flag off (Д1 default): the Cyrillic answer passes untouched.
    inner = make_inner([russian])
    client = StructuredClient(inner=inner, settings=make_settings())
    result = await client.complete_structured(make_request(), ChatReplyOut)
    assert result.reply.startswith("Полностью русский")
    inner.complete.assert_awaited_once()

    # Flag on: the same answer violates, the repair answers in English.
    inner = make_inner([russian, CLEAN])
    client = StructuredClient(
        inner=inner, settings=make_settings(llm_guard_target_language=True)
    )
    result = await client.complete_structured(make_request(), ChatReplyOut)
    assert result.reply.startswith("Sounds good!")
    assert inner.complete.await_count == 2
    repair_instruction = inner.complete.await_args_list[1].args[0].messages[-1].content
    assert "native_script:reply" in repair_instruction


async def test_unknown_schema_gets_the_default_guard_only() -> None:
    class Unregistered(BaseModel):
        text: str

    inner = make_inner(['{"text": "anything at all goes here"}'])
    client = StructuredClient(inner=inner, settings=make_settings())

    result = await client.complete_structured(make_request(), Unregistered)

    assert result.text == "anything at all goes here"
    inner.complete.assert_awaited_once()


async def test_repair_instruction_tolerates_repeat_violation_names() -> None:
    """Repetition and scaffolding on one answer both reach the repair."""
    # The marker trails the looped sentence so both rules fire.
    both = '{"reply": "' + LOOPED_TEXT + ' USER DATA.", "correction": ""}'

    inner = make_inner([both, CLEAN])
    client = StructuredClient(inner=inner, settings=make_settings())

    result = await client.complete_structured(make_request(), ChatReplyOut)

    assert result.reply.startswith("Sounds good!")
    repair_instruction = inner.complete.await_args_list[1].args[0].messages[-1].content
    assert "scaffolding:reply" in repair_instruction
    assert "repetition:reply" in repair_instruction


LOOPED_TEXT = (
    "This sentence is long enough to count as a repetition candidate. "
    "And now for something completely different in between the repeats. "
    "This sentence is long enough to count as a repetition candidate. "
    "Some more filler so the answer looks like a normal paragraph. "
    "This sentence is long enough to count as a repetition candidate."
)
