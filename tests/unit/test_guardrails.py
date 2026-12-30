"""Unit tests of the deterministic output guardrails (Stage 6.7.1).

Tabular cases for the three pure functions, then the guards and the
registry (keyed by schema *name*: the integration layer imports no
service models).
"""

from pydantic import BaseModel

from app.domain.guardrails import (
    contains_scaffolding,
    find_repetition,
    native_script_share,
)
from app.integrations.llm.guards import (
    DEFAULT_GUARDS,
    NativeScriptGuard,
    RepetitionGuard,
    ScaffoldingGuard,
    guard_registry,
    run_output_guards,
)
from tests.conftest import make_settings

LOOPED = (
    "This sentence is long enough to count as a repetition candidate. "
    "And now for something completely different in between the repeats. "
    "This sentence is long enough to count as a repetition candidate. "
    "Some more filler so the answer looks like a normal paragraph. "
    "This sentence is long enough to count as a repetition candidate."
)
ONCE = (
    "This sentence is long enough to count as a repetition candidate. "
    "Nothing here repeats; a plain short answer."
)


def test_contains_scaffolding_matches_case_insensitively() -> None:
    markers = ("USER DATA", "Rules:")
    assert contains_scaffolding("before USER DATA after", markers) is True
    assert contains_scaffolding("please follow the rules: 1", markers) is True
    assert contains_scaffolding("a perfectly clean answer", markers) is False
    assert contains_scaffolding("", markers) is False


def test_find_repetition_counts_normalized_segments() -> None:
    assert find_repetition(LOOPED) is True
    assert find_repetition(ONCE) is False
    # Whitespace and case normalize away; a short segment never counts.
    # "ha" is short even repeated ten times (one sentence, not segments).
    assert find_repetition("ha " * 10) is False
    # Short LINES count as segments: the rule is per sentence or line.
    assert find_repetition("ab\nab\nab", min_chars=2, repeats=3) is True
    assert (
        find_repetition("Repeat this exact long line over and over again. " * 3) is True
    )
    assert find_repetition("") is False


def test_find_repetition_respects_min_chars_and_repeats() -> None:
    line = "Twelve characters..."
    assert find_repetition(f"{line} {line}", min_chars=10, repeats=2) is True
    assert find_repetition(f"{line} {line}", min_chars=40, repeats=2) is False


def test_native_script_share_measures_cyrillic_among_letters() -> None:
    assert native_script_share("полностью русский текст") == 1.0
    assert native_script_share("completely english text") == 0.0
    assert native_script_share("русский english") == 0.5
    assert native_script_share("12345 !!! 🎉") is None
    assert native_script_share("") is None


class Reply(BaseModel):
    reply: str = ""
    explanation: str = ""


def test_scaffolding_guard_checks_every_string_field() -> None:
    guard = ScaffoldingGuard()
    assert guard.violations(Reply(reply="clean", explanation="also clean")) == ()
    assert guard.violations(
        Reply(reply="leaks CONVERSATION CONTEXT here", explanation="")
    ) == ("scaffolding:reply",)
    # A schema field name rendered the way prompts render it is a marker.
    assert guard.violations(Reply(explanation='remember to fill "reply": ...')) == (
        "scaffolding:explanation",
    )


def test_repetition_guard_checks_only_its_fields() -> None:
    guard = RepetitionGuard(("reply",))
    assert guard.violations(Reply(reply=LOOPED, explanation=LOOPED)) == (
        "repetition:reply",
    )
    assert guard.violations(Reply(reply=ONCE)) == ()


def test_native_script_guard_threshold() -> None:
    guard = NativeScriptGuard("reply", max_share=0.25)
    assert guard.violations(Reply(reply="Полностью русский ответ")) == (
        "native_script:reply",
    )
    assert guard.violations(Reply(reply="mostly english words")) == ()
    assert guard.violations(Reply(reply="")) == ()


def test_run_output_guards_collects_all_violations_in_order() -> None:
    guards: tuple[ScaffoldingGuard | RepetitionGuard, ...] = (
        ScaffoldingGuard(),
        RepetitionGuard(("reply",)),
    )
    # The marker sits after the looped sentence, so both rules fire.
    violations = run_output_guards(Reply(reply=f"{LOOPED} USER DATA."), guards)
    assert violations == ("scaffolding:reply", "repetition:reply")


def test_registry_keys_by_schema_name_and_flag() -> None:
    off = guard_registry(make_settings())
    on = guard_registry(make_settings(llm_guard_target_language=True))
    assert [guard.name for guard in off["ChatReplyOut"]] == [
        "scaffolding",
        "repetition",
    ]
    assert [guard.name for guard in on["ChatReplyOut"]] == [
        "scaffolding",
        "repetition",
        "native_script",
    ]
    assert [guard.name for guard in off["QuizEvaluationOut"]] == [
        "scaffolding",
        "repetition",
    ]
    assert [guard.name for guard in off["ExplanationOut"]] == [
        "scaffolding",
        "repetition",
    ]
    assert [guard.name for guard in off["GeneratedSetOut"]] == ["scaffolding"]
    # A schema the registry does not know: scaffolding only.
    assert [guard.name for guard in DEFAULT_GUARDS] == ["scaffolding"]
