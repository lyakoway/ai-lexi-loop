"""Issue a web-client login link for a Telegram account (operator tool).

The normal way to get the link is the bot's ``/web`` command. This does
the same without a running bot — local development without a bot token,
or support for someone who lost the link — so it needs exactly what the
application has: a migrated DATABASE_URL.

Examples:
    uv run python scripts/issue_web_link.py --telegram-id 123456789
    uv run python scripts/issue_web_link.py --telegram-id 123456789 \\
        --base-url http://localhost:8010

Use the real numeric Telegram id: the bot binds the same account on
/start, so the site and the bot then share one profile and one progress.
WEB_BASE_URL (or ``--base-url``) is the address the link points to;
without one the script prints the token itself — the site's login screen
takes it. The link is a credential: it is printed once, here, and is not
logged anywhere else.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

# The project is not an installed package: make `app` importable when
# this script is run from anywhere.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pydantic import ValidationError  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.session import (  # noqa: E402
    build_engine,
    build_session_factory,
    session_scope,
)
from app.repositories import (  # noqa: E402
    AnalyticsRepository,
    ApiTokenRepository,
    UserRepository,
)
from app.services import ApiTokenService, TokenLimitError, UserService  # noqa: E402
from app.services.analytics import AnalyticsService  # noqa: E402
from app.services.tokens import web_login_url  # noqa: E402


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Issue a web-client login link.")
    parser.add_argument(
        "--telegram-id",
        type=int,
        required=True,
        help="numeric Telegram id of the account",
    )
    parser.add_argument(
        "--base-url",
        default="",
        help="site address for the link (default: WEB_BASE_URL)",
    )
    return parser.parse_args(argv)


def load_settings(base_url: str) -> Settings:
    """Application settings; ``--base-url`` goes through the same validation."""
    if base_url:
        return Settings(web_base_url=base_url)
    return Settings()


async def issue(settings: Settings, telegram_id: int) -> int:
    """Register the account if needed, mint a token, print the link."""
    engine = build_engine(settings)
    try:
        factory = build_session_factory(engine)
        async with session_scope(factory) as session:
            users = UserService(
                UserRepository(session), AnalyticsService(AnalyticsRepository(session))
            )
            user, _ = await users.ensure_registered(telegram_id, source="system")
            try:
                issued = await ApiTokenService(ApiTokenRepository(session)).issue(
                    user.id
                )
            except TokenLimitError:
                print(
                    "This account already holds the maximum number of tokens. "
                    "Log out of a web session (it revokes its token) and retry."
                )
                return 2
    finally:
        await engine.dispose()

    if settings.web_base_url:
        print("Login link — it is a credential, do not share or log it:")
        print(f"  {web_login_url(settings.web_base_url, issued.token)}")
    else:
        print("WEB_BASE_URL is not set: paste this token on the site's login screen.")
        print(f"  {issued.token}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    # Settings read `.env` from the working directory: make that the
    # project root, wherever the script was started from.
    os.chdir(PROJECT_ROOT)
    try:
        settings = load_settings(args.base_url)
    except ValidationError as error:
        for item in error.errors():
            print(f"  {item['msg']}", file=sys.stderr)
        return 2
    return asyncio.run(issue(settings, args.telegram_id))


if __name__ == "__main__":
    sys.exit(main())
