"""Tests of the operator script that issues a web login link without a bot."""

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "issue_web_link.py"


@pytest.fixture
def script() -> Iterator[ModuleType]:
    """The script as a module, imported once per test."""
    path_before = list(sys.path)
    spec = importlib.util.spec_from_file_location("issue_web_link", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.path[:] = path_before


def test_script_rejects_a_malformed_site_address(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no developer's .env leaks into the test

    with pytest.raises(ValidationError, match="WEB_BASE_URL"):
        script.load_settings("lexi.example.com")


def test_script_accepts_a_valid_site_address(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")

    settings = script.load_settings("http://localhost:8010/")

    assert settings.web_base_url == "http://localhost:8010"


def test_script_requires_a_telegram_id(script: ModuleType) -> None:
    with pytest.raises(SystemExit):
        script.parse_args([])
