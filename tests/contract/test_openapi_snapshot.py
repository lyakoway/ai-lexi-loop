"""Contract guard: the OpenAPI schema must not drift silently.

The committed snapshot (``tests/contract/openapi.json``) is compared
byte-for-byte against the schema the running app produces. The snapshot
may only move forward additively (a new route, an optional field) and
always in the same commit as the change that causes it:

    UPDATE_API_SNAPSHOT=1 uv run pytest tests/contract
"""

import json
import os
from pathlib import Path

from app.api.app import create_app
from tests.conftest import make_settings

SNAPSHOT_PATH = Path(__file__).resolve().parent / "openapi.json"


def _rendered_schema() -> str:
    """The current OpenAPI document, deterministically serialised."""
    schema = create_app(make_settings()).openapi()
    return json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def test_openapi_matches_snapshot() -> None:
    rendered = _rendered_schema()
    if os.environ.get("UPDATE_API_SNAPSHOT") == "1":
        SNAPSHOT_PATH.write_text(rendered, encoding="utf-8")
        return
    assert rendered == SNAPSHOT_PATH.read_text(encoding="utf-8"), (
        "the OpenAPI schema drifted from tests/contract/openapi.json; "
        "changes must be additive and the snapshot must be regenerated "
        "in the same commit (UPDATE_API_SNAPSHOT=1)"
    )
