#!/usr/bin/env bash
# Run the full quality gate: formatting, lint, types, tests.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "==> black --check"
uv run black --check .

echo "==> ruff check"
uv run ruff check .

echo "==> mypy"
uv run mypy .

echo "==> web client unit tests (node, built-in test runner)"
node --test tests/web/*.test.mjs

echo "==> pre-commit (all hooks)"
uv run pre-commit run --all-files

echo "==> pytest (coverage ratchet)"
uv run pytest -q --cov --cov-report=term-missing

echo "All checks passed."
