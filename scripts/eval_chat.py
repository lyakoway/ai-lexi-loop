"""Eval CLI: run the fixture suite and write a report.

Examples:
    uv run python scripts/eval_chat.py                    # offline, all fixtures
    uv run python scripts/eval_chat.py --limit 3          # quick smoke
    uv run python scripts/eval_chat.py --live             # real LLM (needs env)
    uv run python scripts/eval_chat.py --live --models gpt-4o-mini,gpt-4o

Requires a migrated DATABASE_URL; ``--live`` additionally requires the
LLM_* settings to be configured (LLM_ENABLED=true).
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

# The project is not an installed package: make `app` importable when
# this script is run from anywhere.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

DEFAULT_FIXTURES = PROJECT_ROOT / "tests" / "eval" / "fixtures"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the eval fixture suite.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="use the real configured LLM instead of the scripted fixtures",
    )
    parser.add_argument(
        "--models",
        default="",
        help="comma-separated models for --live comparison "
        "(default: one configured model)",
    )
    parser.add_argument(
        "--judge-model",
        default=None,
        help="model for the LLM judge in --live mode (default: the candidate model)",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="scenarios per kind (first N)"
    )
    parser.add_argument("--horizon-days", type=int, default=7)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--fixtures-dir", type=Path, default=DEFAULT_FIXTURES)
    return parser.parse_args(argv)


async def main_async(argv: list[str]) -> int:
    from app.core.config import Settings
    from app.db.session import session_scope
    from app.eval import EvalConfig, run_eval

    args = parse_args(argv)
    settings = Settings()
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with session_scope(session_factory) as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        print(
            "ERROR: DATABASE_URL is not reachable or not migrated. "
            "Apply migrations first: uv run alembic upgrade head",
            file=sys.stderr,
        )
        await engine.dispose()
        return 1

    if args.live and not settings.llm_enabled:
        print(
            "ERROR: --live requires LLM_ENABLED=true and the LLM_* settings "
            "to be configured.",
            file=sys.stderr,
        )
        await engine.dispose()
        return 1

    models = [model.strip() for model in args.models.split(",") if model.strip()]
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    config = EvalConfig(
        fixtures_dir=args.fixtures_dir,
        output_dir=PROJECT_ROOT / "eval_reports" / timestamp,
        mode="live" if args.live else "offline",
        models=models,
        judge_model=args.judge_model,
        limit=args.limit,
        horizon_days=args.horizon_days,
        seed=args.seed,
    )
    report = await run_eval(config, session_factory, settings)
    await engine.dispose()

    chat = report["models"][0]["chat"]
    quiz = report["models"][0]["quiz"]
    print(f"report written to {config.output_dir}/")
    print(
        f"chat valid={chat['valid_response_rate']} "
        f"relevance={chat['answer_relevance']} | "
        f"quiz valid={quiz['valid_response_rate']} "
        f"match={quiz['error_type_match_rate']}"
    )
    return 0


def main() -> int:
    return asyncio.run(main_async(sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
