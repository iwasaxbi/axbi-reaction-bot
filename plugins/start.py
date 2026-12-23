import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message

import config
from clone_manager import clone_manager
from database import db
from plugins.fsub import get_missing_fsub, send_fsub_prompt
from ui_helper import (
    about_caption,
    back_keyboard,
    help_caption,
    safe_edit_media,
    start_caption,
    start_keyboard,
)

logger = logging.getLogger(__name__)
router = Router(name="start")


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def cmd_start(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return

    user = message.from_user
    is_clone = clone_manager.is_clone(bot.id)

    # Track main bot users in background (non-blocking)
    if not is_clone:
        db.ensure_user(
            user_id=user.id,
            first_name=user.first_name or "",
            username=user.username or "",
        )

    # Parallel FSub check (~200ms) for main bot non-admins
    missing = await get_missing_fsub(bot, user.id)
    if missing:
        await send_fsub_prompt(message, missing)
        return

    try:
        me = await bot.get_me()
        photo = db.get_random_photo("START")
        await message.answer_photo(
            photo=photo,
            caption=start_caption(user.first_name or "User", me.first_name, is_clone=is_clone),
            parse_mode="HTML",
            reply_markup=start_keyboard(
                bot_username=me.username or "",
                is_admin_user=config.is_admin(user.id),
                is_clone=is_clone,
            ),
        )
    except Exception as e:
        logger.debug("cmd_start send failed: %s", e)


@router.callback_query(F.data == "nav:home")
async def cb_nav_home(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    user = callback.from_user
    is_clone = clone_manager.is_clone(bot.id)

    try:
        me = await bot.get_me()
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
    except Exception as e:
        logger.debug("cb_nav_home failed: %s", e)


@router.callback_query(F.data == "nav:help")
async def cb_nav_help(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.message:
        return

    photo = db.get_random_photo("START")
    await safe_edit_media(
        message=callback.message,
        photo=photo,
        caption=help_caption(),
        reply_markup=back_keyboard("nav:home"),
    )


@router.callback_query(F.data == "nav:about")
async def cb_nav_about(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.message:
        return

    try:
        me = await bot.get_me()
        photo = db.get_random_photo("START")
        await safe_edit_media(
            message=callback.message,
            photo=photo,
            caption=about_caption(me.first_name),
            reply_markup=back_keyboard("nav:home"),
        )
    except Exception as e:
        logger.debug("cb_nav_about failed: %s", e)


@router.callback_query(F.data == "nav:close")
async def cb_nav_close(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.message:
        return

    try:
        await callback.message.delete()
    except Exception:
        pass
