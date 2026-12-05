"""Versioned eval fixtures: chat, quiz and TTS scenarios.

Each fixture file is JSON: ``{"version": "...", "scenarios": [...]}``.
The engine refuses to run when the version key is missing — fixtures
evolve together with prompts, and every report records which versions
produced it.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

ScenarioKind = Literal["chat", "quiz", "tts"]


@dataclass(frozen=True)
class Scenario:
    """One eval scenario with its expectation and (offline) script."""

    id: str
    kind: ScenarioKind
    input: dict[str, Any]
    expected: dict[str, Any]
    # The deterministic LLM answer used in offline mode; absent means
    # the scenario expects the pipeline to fail gracefully (invalid
    # output is a first-class eval outcome).
    mock_output: str | None


@dataclass(frozen=True)
class FixtureBundle:
    """All loaded scenarios plus the versions that produced them."""

    versions: dict[str, str]
    scenarios: list[Scenario] = field(default_factory=list)

    def by_kind(self, kind: ScenarioKind) -> list[Scenario]:
        return [scenario for scenario in self.scenarios if scenario.kind == kind]


_FILES: dict[ScenarioKind, str] = {
    "chat": "chat_scenarios.json",
    "quiz": "quiz_scenarios.json",
    "tts": "tts_scenarios.json",
}


def load_fixture_bundle(fixtures_dir: Path) -> FixtureBundle:
    """Load and validate the three fixture files."""
    versions: dict[str, str] = {}
    scenarios: list[Scenario] = []
    for kind, filename in _FILES.items():
        path = fixtures_dir / filename
        payload = json.loads(path.read_text(encoding="utf-8"))
        version = payload.get("version")
        if not isinstance(version, str) or not version:
            raise ValueError(f"{path}: fixture file must declare a version")
        versions[kind] = version
        for raw in payload.get("scenarios", []):
            scenarios.append(
                Scenario(
                    id=str(raw["id"]),
                    kind=kind,
                    input=dict(raw["input"]),
                    expected=dict(raw.get("expected", {})),
                    mock_output=(
                        str(raw["mock_output"]) if "mock_output" in raw else None
                    ),
                )
            )
    ids = [scenario.id for scenario in scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError("scenario ids must be unique across the bundle")
    return FixtureBundle(versions=versions, scenarios=scenarios)
