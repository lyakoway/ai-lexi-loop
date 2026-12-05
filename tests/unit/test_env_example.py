"""Guard against drift between ``.env.example`` and ``Settings``.

Every field of the settings model must have exactly one ``KEY=`` line
in the copy-ready example (and nothing else may define a key), so a
newly added setting cannot ship undocumented. Secret-looking keys must
ship empty.
"""

import re
from pathlib import Path

from app.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"

_KEY_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")


def _documented_keys() -> dict[str, str]:
    """``{key: value}`` of every KEY= line in ``.env.example``."""
    keys: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = _KEY_LINE.match(line)
        if match is not None:
            keys[match.group(1)] = match.group(2)
    return keys


def test_env_example_covers_every_setting_field() -> None:
    expected = {name.upper() for name in Settings.model_fields}
    documented = set(_documented_keys())
    assert documented == expected, (
        f"missing in .env.example: {sorted(expected - documented)}; "
        f"not a Settings field: {sorted(documented - expected)}"
    )


def test_env_example_keeps_secret_values_empty() -> None:
    for key, value in _documented_keys().items():
        # Suffix match: *_API_KEY and *_TOKEN are secrets, *_TOKENS is a
        # token *count* (LLM_MAX_OUTPUT_TOKENS) and ships its default.
        if key.endswith(("KEY", "TOKEN")):
            assert value == "", f"{key} must ship empty in .env.example"
