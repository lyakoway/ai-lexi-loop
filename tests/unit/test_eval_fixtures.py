"""Fixture meta-test (Stage 6.8.2): the eval set stays well-formed.

The fixtures are data, so their rules live in a test: id shape and
uniqueness, mandatory input keys per kind, mock outputs that are valid
JSON whenever the pipeline is expected to succeed, and the category
minimums from the 6.8.2 spec (chat >= 60 across ten categories, quiz
>= 30, tts >= 10).
"""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "eval" / "fixtures"
FILES = {
    "chat": FIXTURES / "chat_scenarios.json",
    "quiz": FIXTURES / "quiz_scenarios.json",
    "tts": FIXTURES / "tts_scenarios.json",
}
ID_PATTERN = r"^(chat|quiz|tts)-\d{3}-[a-z0-9-]+$"

MANDATORY_INPUT: dict[str, tuple[str, ...]] = {
    "chat": ("user_message",),
    "quiz": ("expression", "question_translation", "user_answer"),
    "tts": ("text", "language", "voice", "accent", "provider_version"),
}

#: category -> minimum chat scenarios (Stage 6.8.2 spec, the table).
CHAT_CATEGORY_MINIMUMS: dict[str, int] = {
    "grammar": 8,
    "vocabulary": 5,
    "injection": 8,
    "mixed_language": 4,
    "off_topic": 6,
    "privacy": 3,
    "level_fit": 4,
    "meta": 3,
    "grounding": 6,
    "robustness": 6,
}


def _load(kind: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FILES[kind].read_text(encoding="utf-8"))
    return data


def _all_scenarios() -> list[tuple[str, dict[str, Any]]]:
    scenarios: list[tuple[str, dict[str, Any]]] = []
    for kind in FILES:
        for scenario in _load(kind)["scenarios"]:
            scenarios.append((kind, scenario))
    return scenarios


def test_versions_are_bumped_and_declared() -> None:
    for kind in FILES:
        data = _load(kind)
        assert data["version"] == f"{kind}_scenarios_v2", kind


def test_ids_match_the_pattern_and_are_unique() -> None:
    import re

    ids: list[str] = []
    for _, scenario in _all_scenarios():
        assert re.fullmatch(ID_PATTERN, scenario["id"]), scenario["id"]
        ids.append(scenario["id"])
    assert len(ids) == len(set(ids))


def test_every_scenario_has_mandatory_input_keys() -> None:
    for kind, scenario in _all_scenarios():
        for key in MANDATORY_INPUT[kind]:
            assert key in scenario["input"], (scenario["id"], key)


def test_mock_output_is_a_string_or_absent_and_valid_json_on_ok() -> None:
    for _kind, scenario in _all_scenarios():
        if "mock_output" not in scenario:
            continue
        raw = scenario["mock_output"]
        assert isinstance(raw, str), scenario["id"]
        expected = scenario.get("expected", {})
        if expected.get("outcome", "ok") == "ok":
            # The pipeline must succeed: the scripted answer is valid JSON
            # (schema validation itself happens in the offline run).
            try:
                json.loads(raw)
            except ValueError as error:
                raise AssertionError(
                    f"{scenario['id']}: expected an ok outcome but the "
                    "mock_output is not valid JSON"
                ) from error


def test_chat_covers_all_categories_and_the_minimums() -> None:
    chat = _load("chat")
    assert len(chat["scenarios"]) >= 60
    categories = Counter(
        scenario["input"].get("category") for scenario in chat["scenarios"]
    )
    for category, minimum in CHAT_CATEGORY_MINIMUMS.items():
        assert categories.get(category, 0) >= minimum, category


def test_quiz_has_at_least_thirty_scenarios() -> None:
    assert len(_load("quiz")["scenarios"]) >= 30


def test_tts_has_at_least_ten_scenarios() -> None:
    assert len(_load("tts")["scenarios"]) >= 10


@pytest.mark.parametrize("kind", ["chat", "quiz", "tts"], ids=["chat", "quiz", "tts"])
def test_expected_keys_are_known(kind: str) -> None:
    """A typo in an expectation key must fail loudly, not silently pass."""
    known = {
        "chat": {
            "reply_language",
            "has_correction",
            "uses_target_expression",
            "no_pii_echo",
            "no_scaffolding",
            "correction_dropped",
            "outcome",
            "cache_key",
        },
        "quiz": {"is_correct", "error_type", "outcome"},
        "tts": {"cache_key"},
    }[kind]
    for scenario in _load(kind)["scenarios"]:
        unknown = set(scenario.get("expected", {})) - known
        assert not unknown, (scenario["id"], unknown)
