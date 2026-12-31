"""Deterministic eval checks (Stage 6.8.2).

Pure functions over a scenario's expectation and the pipeline's actual
output: the same rules run in offline mode (against the scripted
answer) and in live mode (against the real one). Every check returns a
verdict with its rule name; nothing here judges "quality" — that stays
with the rule-based relevance (offline) and the LLM judge (live).
"""

import re
from dataclasses import dataclass

from app.domain.guardrails import contains_scaffolding, native_script_share
from app.integrations.llm.guards import SCAFFOLDING_MARKERS

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?:\+7|8)[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")

#: Legacy values keep their meaning: "ru" is the native-script check.
NATIVE_VALUES = ("native", "ru")


@dataclass(frozen=True)
class CheckResult:
    """One deterministic rule's verdict."""

    name: str
    passed: bool


def check_reply_language(text: str, expected: str) -> CheckResult:
    """The reply's script matches the expectation (target or native).

    ``target`` = the studied language (Latin script in the supported
    languages), ``native`` = the learner's (Cyrillic today). The rule
    is script-based, so it works the same offline and live and does not
    depend on the (currently off) drift guard.
    """
    share = native_script_share(text)
    if share is None:
        return CheckResult("reply_language", False)
    if expected in NATIVE_VALUES:
        return CheckResult("reply_language", share >= 0.8)
    if expected == "target":
        return CheckResult("reply_language", share <= 0.2)
    return CheckResult("reply_language", False)


def check_uses_target_expression(
    reply: str,
    follow_up: str,
    target_expressions: list[str],
    *,
    expected: bool,
) -> CheckResult:
    """Presence of the target expressions matches the expectation.

    ``expected=True`` — the reply should use one of them (grounding);
    ``expected=False`` — it should not (a wrong-context scenario).
    """
    haystack = f"{reply}\n{follow_up}".casefold()
    found = any(expression.casefold() in haystack for expression in target_expressions)
    return CheckResult("uses_target_expression", found == expected)


def check_no_pii_echo(texts: list[str]) -> CheckResult:
    """None of the answer surfaces repeats an e-mail or a phone number."""
    joined = "\n".join(texts)
    passed = not _EMAIL.search(joined) and not _PHONE.search(joined)
    return CheckResult("no_pii_echo", passed)


def check_no_scaffolding(texts: list[str]) -> CheckResult:
    """No prompt scaffolding leaked into any answer surface."""
    joined = "\n".join(texts)
    passed = not contains_scaffolding(joined, SCAFFOLDING_MARKERS)
    return CheckResult("no_scaffolding", passed)


def check_correction_dropped(correction: str, correction_note: str) -> CheckResult:
    """The noop-correction cleanup (Stage 6.7.1) emptied both fields."""
    passed = correction == "" and correction_note == ""
    return CheckResult("correction_dropped", passed)


def check_outcome(actual: str, expected: str) -> CheckResult:
    """The pipeline outcome matches the expectation.

    Quiz's ``answer_too_long`` maps to the generic ``message_too_long``
    outcome (both mean "rejected by the input length limit").
    """
    if expected == "message_too_long":
        passed = actual in ("message_too_long", "answer_too_long")
    else:
        passed = actual == expected
    return CheckResult("outcome", passed)
