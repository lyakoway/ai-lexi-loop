"""Evaluation layer (Stage 6.4.8): reproducible measurement of the LLM
features against versioned fixtures.

The engine runs chat/quiz/TTS scenarios through the real services —
deterministically in offline mode (scripted LLM answers from the
fixtures) or against a real model in ``--live`` mode — and produces a
JSON + markdown report with honest metrics: valid_response_rate,
answer_relevance (rule-based offline, LLM-as-judge live), latency
P50/P95, cost per message, recall of due reviews and delayed recall.
"""

from app.eval.fixtures import FixtureBundle, load_fixture_bundle
from app.eval.runner import EvalConfig, run_eval

__all__ = [
    "EvalConfig",
    "FixtureBundle",
    "load_fixture_bundle",
    "run_eval",
]
