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
    safe_send_photo_or_text,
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


async def is_bot_admin(bot: Bot, chat_id: int | str) -> tuple[bool, str]:
    """Verify the bot is an admin in the target channel before adding it to FSub."""
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=chat_id, user_id=me.id)
        if member.status in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}:
            return True, "OK"
        return False, "Bot is in the channel, but not promoted as Admin."
    except Exception as e:
        return False, str(e)


async def _check_single_channel(
    bot: Bot,
    user_id: int,
    channel: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the channel dict if the user has NOT joined, else None."""
    cid = channel["channel_id"]
    try:
        member = await bot.get_chat_member(chat_id=cid, user_id=user_id)
        if member.status in _JOINED_STATUSES:
            return None
        return channel
    except Exception as e:
        # Log as warning so Render logs clearly show if bot lost admin rights in a channel
        logger.warning("FSub check failed for channel %s (user %s): %s", cid, user_id, e)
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
    """Send the FSub gate with global shuffle-bag photo and automatic text fallback."""
    first = message.from_user.first_name if message.from_user else "User"
    photo = db.get_random_photo()
    await safe_send_photo_or_text(
        message=message,
        photo=photo,
        caption=fsub_caption(first),
        reply_markup=fsub_keyboard(missing),
    )


@router.callback_query(F.data == "fsub:verify")
async def cb_fsub_verify(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return

    user = callback.from_user
    missing = await get_missing_fsub(bot, user.id)

    if missing:
        await callback.answer(
            "✦ ᴏᴏᴘs, ɴᴏᴛ ʏᴇᴛ ~ ᴊᴏɪɴ ᴀʟʟ ᴄʜᴀɴɴᴇʟs ꜰɪʀsᴛ ✧",
            show_alert=True,
        )
        photo = db.get_random_photo()
        await safe_edit_media(
            message=callback.message,
            photo=photo,
            caption=fsub_caption(user.first_name or "User"),
            reply_markup=fsub_keyboard(missing),
        )
        return

    await callback.answer()  # 0ms instant ack
    me = await bot.get_me()
    is_clone = clone_manager.is_clone(bot.id)
    photo = db.get_random_photo()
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
