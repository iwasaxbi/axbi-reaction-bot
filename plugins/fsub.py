import asyncio
import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.types import CallbackQuery, Message

import config
from clone_manager import clone_manager
from database import db
from ui_helper import (
    fsub_caption,
    fsub_keyboard,
    safe_edit_media,
    start_caption,
    start_keyboard,
)

logger = logging.getLogger(__name__)
router = Router(name="fsub")

_JOINED_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}


async def _check_single_channel(
    bot: Bot,
    user_id: int,
    channel: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the channel dict if the user has NOT joined, else None."""
    try:
        member = await bot.get_chat_member(chat_id=channel["channel_id"], user_id=user_id)
        if member.status in _JOINED_STATUSES:
            return None
        return channel
    except Exception as e:
        # If the bot lacks access or channel is unreachable, fail open so users aren't locked out
        logger.debug("FSub check skipped for channel %s: %s", channel.get("channel_id"), e)
        return None


async def get_missing_fsub(bot: Bot, user_id: int) -> list[dict[str, Any]]:
    """Check all FSub channels in parallel (~200ms) using asyncio.gather."""
    if config.is_admin(user_id) or clone_manager.is_clone(bot.id):
        return []

    channels = db.get_fsub_channels()
    if not channels:
        return []

    results = await asyncio.gather(
        *(_check_single_channel(bot, user_id, ch) for ch in channels),
        return_exceptions=True,
    )
    return [r for r in results if isinstance(r, dict)]


async def send_fsub_prompt(message: Message, missing: list[dict[str, Any]]) -> None:
    """Send the FSub gate photo with RAM-cached photo and 2-column join grid."""
    first = message.from_user.first_name if message.from_user else "User"
    photo = db.get_random_photo("FSUB")
    await message.answer_photo(
        photo=photo,
        caption=fsub_caption(first),
        parse_mode="HTML",
        reply_markup=fsub_keyboard(missing),
    )


@router.callback_query(F.data == "fsub:verify")
async def cb_fsub_verify(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    user = callback.from_user
    missing = await get_missing_fsub(bot, user.id)

    if missing:
        photo = db.get_random_photo("FSUB")
        await safe_edit_media(
            message=callback.message,
            photo=photo,
            caption=fsub_caption(user.first_name or "User"),
            reply_markup=fsub_keyboard(missing),
        )
        return

    # User has joined all channels — transition in-place to the Start menu
    me = await bot.get_me()
    is_clone = clone_manager.is_clone(bot.id)
    photo = db.get_random_photo("START")
    await safe_edit_media(
        message=callback.message,
        photo=photo,
        caption=start_caption(user.first_name or "User", me.first_name, is_clone=is_clone),
        reply_markup=start_keyboard(
            bot_username=me.username or "",
            is_admin_user=config.is_admin(user.id),
            is_clone=is_clone,
        ),
    )
