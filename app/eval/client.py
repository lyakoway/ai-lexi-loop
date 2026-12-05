"""Deterministic LLM client for offline eval runs.

Replays the scripted answers from the fixtures through the real
schema-validation pipeline (``parse_structured``), so offline runs
exercise exactly the same structured-output path as production —
including deliberate invalid-output scenarios.
"""

from typing import Any

from pydantic import BaseModel

from app.integrations.llm.client import parse_structured
from app.integrations.llm.schemas import LlmRequest, LlmResponse


class ScriptedLlmClient:
    """Pops the next scripted content per call; empty queue → "{}"."""

    def __init__(self, contents: list[str]) -> None:
        self._contents = list(contents)
        self.requests: list[LlmRequest] = []

    async def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        content = self._contents.pop(0) if self._contents else "{}"
        return LlmResponse(content=content, model="eval-scripted", provider="scripted")

    async def complete_structured(
        self, request: LlmRequest, schema: type[BaseModel]
    ) -> Any:
        response = await self.complete(request)
        return parse_structured(response.content, schema)
