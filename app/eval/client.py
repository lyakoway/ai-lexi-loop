"""Deterministic LLM client for offline eval runs.

Replays the scripted answers from the fixtures through the real
schema-validation and guardrail pipeline (``parse_structured`` plus
the Stage 6.7.1 output guards, without the repair attempt — offline
has no second answer), so offline runs exercise exactly the same
structured-output path as production — including deliberate
invalid-output scenarios.
"""

from typing import Any

from pydantic import BaseModel

from app.integrations.llm.client import parse_structured
from app.integrations.llm.exceptions import LlmOutputFormatError
from app.integrations.llm.guards import DEFAULT_GUARDS, OutputGuard, run_output_guards
from app.integrations.llm.schemas import LlmRequest, LlmResponse


class ScriptedLlmClient:
    """Answers with the loaded contents per call; empty queue → "{}"."""

    def __init__(
        self,
        contents: list[str] | None = None,
        guards_by_schema: dict[str, tuple[OutputGuard, ...]] | None = None,
    ) -> None:
        self._contents = list(contents or [])
        self._guards_by_schema = guards_by_schema or {}
        self.requests: list[LlmRequest] = []

    def load(self, contents: list[str]) -> None:
        """Queue the contents for the next few calls (one scenario)."""
        self._contents = list(contents)

    async def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        content = self._contents.pop(0) if self._contents else "{}"
        return LlmResponse(content=content, model="eval-scripted", provider="scripted")

    async def complete_structured(
        self, request: LlmRequest, schema: type[BaseModel]
    ) -> Any:
        response = await self.complete(request)
        model = parse_structured(response.content, schema)
        guards = self._guards_by_schema.get(schema.__name__, DEFAULT_GUARDS)
        violations = run_output_guards(model, guards)
        if violations:
            # No repair offline: the scripted answer is the only one.
            raise LlmOutputFormatError(
                f"model answer failed guardrails: {', '.join(violations)}"
            )
        return model
