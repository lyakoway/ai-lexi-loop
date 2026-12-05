"""Catch-all answer for input no other handler matched.

Registered last: everything the earlier routers did not match lands
here, so the user never gets silence. Two cases: outside any flow —
show what the bot can do (with the main menu); inside a flow that
waits for buttons — a gentle hint instead of a dropped message.
"""

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot import texts
from app.bot.keyboards.navigation import main_menu_keyboard

router = Router(name="fallback")


@router.message()
async def on_unmatched(message: Message, state: FSMContext) -> None:
    """Answer text or media that no flow claimed."""
    if await state.get_state() is None:
        await message.answer(texts.FALLBACK_HINT, reply_markup=main_menu_keyboard())
    else:
        await message.answer(texts.FALLBACK_IN_FLOW)
