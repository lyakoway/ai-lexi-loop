"""Handler for ``/web``: a login link into the web client.

Authentication is the user's personal API token, delivered through this
already trusted chat — the same token ``/token`` prints. Here it travels
inside the link's URL fragment instead of the message text: Telegram
shows a button, the page moves the token into browser storage on arrival
and removes it from the address bar.
"""

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot import texts
from app.core.config import Settings
from app.repositories import StorageError
from app.services import ApiTokenService, TokenLimitError, UserService
from app.services.tokens import MAX_TOKENS_PER_USER, web_login_url

logger = logging.getLogger(__name__)

router = Router(name="web")


@router.message(Command("web"))
async def cmd_web(
    message: Message,
    user_service: UserService,
    token_service: ApiTokenService,
    settings: Settings,
) -> None:
    """Send the site's login link, or say the web version is off.

    One link is one token: a new ``/web`` issues a new one, and logging
    out on the site revokes it. Without ``WEB_BASE_URL`` there is no site
    address to link to, and the user is told so instead of getting a
    dead button.
    """
    if message.from_user is None:
        return
    if not settings.web_base_url:
        await message.answer(texts.WEB_DISABLED)
        return
    try:
        user, _ = await user_service.ensure_registered(message.from_user.id)
        issued = await token_service.issue(user.id)
    except TokenLimitError:
        await message.answer(
            texts.TOKEN_LIMIT_REACHED.format(limit=MAX_TOKENS_PER_USER)
        )
        return
    except StorageError:
        logger.exception(
            "failed to issue a web login token, telegram_user_id=%s",
            message.from_user.id,
        )
        await message.answer(texts.TOKEN_ISSUE_FAILED)
        return
    logger.info("issued web login token id=%s for user_id=%s", issued.id, user.id)
    await message.answer(
        texts.WEB_LINK_TEXT,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=texts.BTN_OPEN_SITE,
                        url=web_login_url(settings.web_base_url, issued.token),
                    )
                ]
            ]
        ),
    )
