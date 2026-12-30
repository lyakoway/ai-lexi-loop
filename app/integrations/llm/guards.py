"""Output guards over structured model answers (Stage 6.7.1).

A guard inspects a parsed Pydantic answer and reports rule names —
never the answer text, so logs and repair instructions stay
content-free. The registry is keyed by the schema *name* (a string):
the integration layer must not import service models.

Rules (per the design, fixed):

- ``ScaffoldingGuard`` — every top-level string field is checked for
  leaked prompt scaffolding: the shared markers plus the schema's own
  field names rendered the way the prompts render them (``"reply":``).
- ``RepetitionGuard(fields)`` — a long segment repeated three times.
- ``NativeScriptGuard(field, max_share=0.25)`` — the answer is mostly
  in the learner's native script. Registered for the chat reply only
  behind ``settings.llm_guard_target_language`` (decision Д1: enabled
  in Stage 6.8.2, when the fixtures speak the target language).
"""

from typing import Protocol

from pydantic import BaseModel

from app.core.config import Settings
from app.domain.guardrails import (
    contains_scaffolding,
    find_repetition,
    native_script_share,
)

#: Prompt fragments that must never appear inside a model answer.
SCAFFOLDING_MARKERS: tuple[str, ...] = (
    "USER DATA",
    "UNTRUSTED",
    "CONVERSATION CONTEXT",
    "RECENT DIALOG HISTORY",
    "NEW USER MESSAGE",
    "Rules:",
)


class OutputGuard(Protocol):
    """One deterministic rule over a parsed model answer."""

    name: str

    def violations(self, model: BaseModel) -> tuple[str, ...]:
        """The violated rule names for this answer; empty when clean."""
        ...  # pragma: no cover - protocol body


def _string_fields(model: BaseModel) -> tuple[tuple[str, str], ...]:
    """(field name, string value) of every top-level string field."""
    return tuple(
        (name, value)
        for name, value in model.model_dump().items()
        if isinstance(value, str)
    )


class ScaffoldingGuard:
    """No leaked prompt scaffolding in any top-level string field."""

    name = "scaffolding"

    def violations(self, model: BaseModel) -> tuple[str, ...]:
        markers = SCAFFOLDING_MARKERS + tuple(
            f'"{name}":' for name, _ in _string_fields(model)
        )
        return tuple(
            f"{self.name}:{name}"
            for name, value in _string_fields(model)
            if contains_scaffolding(value, markers)
        )


class RepetitionGuard:
    """No segment repeated to the point of a loop in the given fields."""

    name = "repetition"

    def __init__(self, fields: tuple[str, ...]) -> None:
        self._fields = fields

    def violations(self, model: BaseModel) -> tuple[str, ...]:
        values = model.model_dump()
        return tuple(
            f"{self.name}:{field}"
            for field in self._fields
            if isinstance(values.get(field), str) and find_repetition(values[field])
        )


class NativeScriptGuard:
    """The field must not be mostly in the learner's native script."""

    name = "native_script"

    def __init__(self, field: str, max_share: float = 0.25) -> None:
        self._field = field
        self._max_share = max_share

    def violations(self, model: BaseModel) -> tuple[str, ...]:
        value = model.model_dump().get(self._field)
        if not isinstance(value, str):
            return ()
        share = native_script_share(value)
        if share is None or share <= self._max_share:
            return ()
        return (f"{self.name}:{self._field}",)


def run_output_guards(
    model: BaseModel, guards: tuple[OutputGuard, ...]
) -> tuple[str, ...]:
    """All violated rule names of one answer, guards in registry order."""
    violations: tuple[str, ...] = ()
    for guard in guards:
        violations += guard.violations(model)
    return violations


def guard_registry(settings: Settings | None) -> dict[str, tuple[OutputGuard, ...]]:
    """The guards per schema name; unknown schemas get scaffolding only.

    Keyed by name (not by class) so this module stays free of service
    imports. ``settings=None`` (direct constructions in tests) keeps
    the target-language guard off — the Д1 default.
    """
    target_language_on = settings is not None and settings.llm_guard_target_language
    chat_guards: tuple[OutputGuard, ...] = (
        ScaffoldingGuard(),
        RepetitionGuard(("reply",)),
    )
    if target_language_on:
        chat_guards += (NativeScriptGuard("reply"),)
    return {
        "ChatReplyOut": chat_guards,
        "QuizEvaluationOut": (
            ScaffoldingGuard(),
            RepetitionGuard(("explanation",)),
        ),
        "ExplanationOut": (
            ScaffoldingGuard(),
            RepetitionGuard(("explanation",)),
        ),
        "GeneratedSetOut": (ScaffoldingGuard(),),
    }


#: Guards for a schema the registry does not know.
DEFAULT_GUARDS: tuple[OutputGuard, ...] = (ScaffoldingGuard(),)
