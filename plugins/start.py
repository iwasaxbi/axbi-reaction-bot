import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import config
from clone_manager import clone_manager
from database import db
from plugins.fsub import get_missing_fsub, send_fsub_prompt
from ui_helper import (
    about_caption,
    about_keyboard,
    add_bot_caption,
    add_bot_keyboard,
    back_keyboard,
    help_caption,
    safe_delete_message,
    safe_edit_caption,
    safe_edit_media,
    safe_edit_text,
    safe_send_photo_or_text,
    start_caption,
    start_keyboard,
)

logger = logging.getLogger(__name__)
router = Router(name="start")


def _should_rotate_media() -> bool:
    """Use edit_message_media when global pool has 2+ photos; otherwise fastest edit_caption."""
    return db.get_photo_count() > 1


async def _render_menu_in_place(
    message: Message,
    caption: str,
    reply_markup,
) -> None:
    """Zero-flicker in-place transition with automatic text fallback."""
    photo = db.get_random_photo()

    if message.photo:
        if _should_rotate_media():
            await safe_edit_media(message, photo, caption, reply_markup)
            return

        edited = await safe_edit_caption(message, caption, reply_markup)
        if edited is None:
            await safe_edit_media(message, photo, caption, reply_markup)
        return

    edited = await safe_edit_text(message, caption, reply_markup)
    if edited is None:
        await safe_send_photo_or_text(message, photo, caption, reply_markup)


# =============================================================================
# /start & HOME / ADD BOT / HELP / ABOUT NAVIGATION
# =============================================================================


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user or user.is_bot:
        return

    await state.clear()
    is_clone = clone_manager.is_clone(bot.id)

    # Non-blocking background DB sync for main bot users
    if not is_clone:
        db.ensure_user(
            user_id=user.id,
            first_name=user.first_name or "",
            username=user.username or "",
        )

    # Parallel FSub gate (~200ms) for main bot non-admins
    missing = await get_missing_fsub(bot, user.id)
    if missing:
        await send_fsub_prompt(message, missing)
        return

    try:
        me = await bot.get_me()
        photo = db.get_random_photo()
        caption = start_caption(user.first_name or "User", me.first_name, is_clone=is_clone)
        kb = start_keyboard(
            bot_username=me.username or "",
            is_admin_user=config.is_admin(user.id),
            is_clone=is_clone,
        )
        await safe_send_photo_or_text(
            message=message,
            photo=photo,
            caption=caption,
            reply_markup=kb,
        )
    except Exception as e:
        logger.error("cmd_start send failed: %s", e)


@router.callback_query(F.data == "nav:home")
async def cb_nav_home(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.from_user or not callback.message:
        return

    user = callback.from_user
    is_clone = clone_manager.is_clone(bot.id)

    try:
        me = await bot.get_me()
        caption = start_caption(user.first_name or "User", me.first_name, is_clone=is_clone)
        kb = start_keyboard(
            bot_username=me.username or "",
            is_admin_user=config.is_admin(user.id),
            is_clone=is_clone,
        )
        await _render_menu_in_place(callback.message, caption, kb)
    except Exception as e:
        logger.error("cb_nav_home failed: %s", e)


@router.callback_query(F.data == "nav:addbot")
async def cb_nav_addbot(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.message:
        return

    try:
        me = await bot.get_me()
        await _render_menu_in_place(
            callback.message,
            add_bot_caption(me.first_name),
            add_bot_keyboard(me.username or ""),
        )
    except Exception as e:
        logger.error("cb_nav_addbot failed: %s", e)


@router.callback_query(F.data == "nav:help")
async def cb_nav_help(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.message:
        return

    await _render_menu_in_place(
        callback.message,
        help_caption(),
        back_keyboard("nav:home"),
    )


@router.callback_query(F.data == "nav:about")
async def cb_nav_about(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.message:
        return

    try:
        me = await bot.get_me()
        await _render_menu_in_place(
            callback.message,
            about_caption(me.first_name, db.get_reaction_emojis()),
            about_keyboard(),
        )
    except Exception as e:
        logger.error("cb_nav_about failed: %s", e)


@router.callback_query(F.data == "nav:close")
async def cb_nav_close(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.message:
        return

    await safe_delete_message(bot, callback.message.chat.id, callback.message.message_id)
