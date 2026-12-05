"""Smoke test for the eval layer (Stage 6.4.8).

Runs the eval engine on three fixtures through the real services and
asserts the report artifacts exist and no metric is NaN — so the eval
suite cannot silently rot. The strict JSON writer would raise on NaN
anyway; this test pins the behaviour at the API level.
"""

import json
import math
import os
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.session import SessionFactory
from app.eval import EvalConfig, load_fixture_bundle, run_eval
from tests.conftest import make_settings
from tests.integration.conftest import TEST_DATABASE_URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("TEST_DATABASE_URL"),
        reason="TEST_DATABASE_URL is not set; requires PostgreSQL",
    ),
]

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "eval" / "fixtures"

RATIO_METRICS = (
    ("chat", "valid_response_rate"),
    ("chat", "answer_relevance"),
    ("quiz", "valid_response_rate"),
    ("quiz", "error_type_match_rate"),
    ("tts", "cache_key_pin_pass_rate"),
    ("tts", "cache_hit_rate"),
    ("tts", "voice_config_pass_rate"),
    ("scheduling", "recall_of_due"),
)


def _metric(payload: dict[str, object], section: str, metric: str) -> object:
    """Chat/quiz metrics live under models[0]; tts/scheduling on top."""
    if section in ("chat", "quiz"):
        return payload["models"][0][section][metric]  # type: ignore[index]
    return payload[section][metric]  # type: ignore[index]


def make_eval_settings() -> Settings:
    return make_settings(
        database_url=TEST_DATABASE_URL,
        llm_chat_min_interval_seconds=0.0,
    )


async def test_eval_smoke_three_fixtures_report_and_metrics(
    migrated_db: None, session_factory: SessionFactory, tmp_path: Path
) -> None:
    bundle = load_fixture_bundle(FIXTURES_DIR)
    assert len(bundle.scenarios) >= 20  # the versioned set is in place

    config = EvalConfig(
        fixtures_dir=FIXTURES_DIR,
        output_dir=tmp_path,
        mode="offline",
        models=[],
        limit=3,  # three scenarios per kind, per the DoD
        seed=42,
    )
    await run_eval(config, session_factory, make_eval_settings())

    # Artifacts exist.
    report_json = tmp_path / "report.json"
    report_md = tmp_path / "report.md"
    assert report_json.is_file() and report_md.is_file()

    # Strict JSON: parses cleanly and carries no NaN anywhere.
    payload = json.loads(report_json.read_text(encoding="utf-8"))
    assert "NaN" not in report_json.read_text(encoding="utf-8")
    _assert_no_nan(payload)

    # Reproducibility metadata.
    assert payload["meta"]["seed"] == 42
    assert payload["meta"]["fixture_versions"]["chat"] == "chat_scenarios_v1"
    assert payload["meta"]["prompt_versions"]["quiz"] == "quiz_grade_v1"
    assert payload["meta"]["git_commit"]

    # Limited run: three scenarios per kind.
    assert payload["models"][0]["chat"]["scenarios"] == 3
    assert payload["models"][0]["quiz"]["scenarios"] == 3
    assert payload["tts"]["scenarios"] == 3

    # Ratios are proper numbers in [0, 1] or None — never NaN.
    for section, metric in RATIO_METRICS:
        value = _metric(payload, section, metric)
        if value is None:
            continue
        assert isinstance(value, (int, float)), (section, metric, value)
        assert 0.0 <= value <= 1.0, (section, metric, value)

    # Honesty notes are present: no "measured quality" overclaims.
    assert payload["honesty_notes"]


def _assert_no_nan(payload: object) -> None:
    if isinstance(payload, dict):
        for value in payload.values():
            _assert_no_nan(value)
    elif isinstance(payload, list):
        for value in payload:
            _assert_no_nan(value)
    elif isinstance(payload, float):
        assert not math.isnan(payload)
