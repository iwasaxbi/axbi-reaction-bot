import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from clone_manager import clone_manager
from database import db
from plugins.fsub import get_missing_fsub, send_fsub_prompt
from ui_helper import esc, make_btn, safe_edit_media

logger = logging.getLogger(__name__)
router = Router(name="clone")


class CloneState(StatesGroup):
    waiting_for_token = State()


# =============================================================================
# UI BUILDERS FOR CLONE MENUS
# =============================================================================


def _clone_prompt_caption(user_id: int, current_count: int) -> str:
    limit_txt = "ᴜɴʟɪᴍɪᴛᴇᴅ" if config.is_admin(user_id) else f"{current_count}/{config.MAX_USER_CLONES}"
    return (
        f"✦ <b>» ᴄʟᴏɴᴇ ʏᴏᴜʀ ᴏᴡɴ ʙᴏᴛ 🤖</b>\n\n"
        f"<blockquote>"
        f"1. ᴏᴘᴇɴ <b>@BotFather</b> &amp; ᴄʀᴇᴀᴛᴇ ᴀ ɴᴇᴡ ʙᴏᴛ.\n"
        f"2. ᴄᴏᴘʏ ᴛʜᴇ <b>ᴀᴘɪ ᴛᴏᴋᴇɴ</b>.\n"
        f"3. ꜱᴇɴᴅ ᴛʜᴇ ᴛᴏᴋᴇɴ ʜᴇʀᴇ (ᴏʀ ᴜꜱᴇ <code>/clone &lt;token&gt;</code>).\n\n"
        f"• <b>ʏᴏᴜʀ ꜱʟᴏᴛꜱ:</b> <code>{limit_txt}</code>"
        f"</blockquote>"
    )


def _clone_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="clone:cancel", style="danger"),
            ]
        ]
    )


def _mybots_view(
    user_id: int,
    clones: list[dict[str, Any]],
) -> tuple[str, InlineKeyboardMarkup]:
    limit_txt = "∞" if config.is_admin(user_id) else str(config.MAX_USER_CLONES)
    if not clones:
        caption = (
            f"✦ <b>» ᴍʏ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ (0/{limit_txt}) 🤖</b>\n\n"
            f"<blockquote>"
            f"ʏᴏᴜ ʜᴀᴠᴇ ɴᴏ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ ʏᴇᴛ.\n"
            f"ᴛᴀᴘ <b>ᴄʟᴏɴᴇ ʙᴏᴛ</b> ʙᴇʟᴏᴡ ᴛᴏ ᴅᴇᴘʟᴏʏ ʏᴏᴜʀ ꜰɪʀꜱᴛ ʙᴏᴛ!"
            f"</blockquote>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [make_btn("+ ᴄʟᴏɴᴇ ʙᴏᴛ", callback_data="clone:start", style="primary")],
                [
                    make_btn("« ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                    make_btn("✕ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ", callback_data="nav:close", style="danger"),
                ],
            ]
        )
        return caption, kb

    lines = []
    rows: list[list[InlineKeyboardButton]] = []
    for idx, c in enumerate(clones, start=1):
        bid = c["_id"]
        uname = c.get("username") or str(bid)
        paused = bool(c.get("paused"))
        running = clone_manager.is_running(bid)
        status = "🔴 ᴘᴀᴜꜱᴇᴅ" if paused else ("🟢 ᴀᴄᴛɪᴠᴇ" if running else "🟡 ꜱᴛᴀʀᴛɪɴɢ")
        lines.append(f"{idx}. <b>@{esc(uname)}</b> — {status}")

        toggle_label = f"▶ ʀᴇꜱᴜᴍᴇ @{uname}" if paused else f"⏸ ᴘᴀᴜꜱᴇ @{uname}"
        rows.append([
            make_btn(toggle_label, callback_data=f"clone:toggle:{bid}", style="primary"),
            make_btn("🗑 ʀᴇᴍᴏᴠᴇ", callback_data=f"clone:remove:{bid}", style="danger"),
        ])

    rows.append([
        make_btn("+ ᴄʟᴏɴᴇ ʙᴏᴛ", callback_data="clone:start", style="primary"),
        make_btn("« ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
    ])

    caption = (
        f"✦ <b>» ᴍʏ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ ({len(clones)}/{limit_txt}) 🤖</b>\n\n"
        f"<blockquote>" + "\n".join(lines) + "</blockquote>"
    )
    return caption, InlineKeyboardMarkup(inline_keyboard=rows)


async def _process_token(message: Message, token: str) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id

    # Delete user's token message immediately for security
    try:
        await message.delete()
    except Exception:
        pass

    status_msg = await message.answer(
        "✦ <b>» ᴠᴇʀɪꜰʏɪɴɢ ᴛᴏᴋᴇɴ &amp; ᴅᴇᴘʟᴏʏɪɴɢ ᴄʟᴏɴᴇ... ⚡</b>",
        parse_mode="HTML",
    )

    ok, msg_text, info = await clone_manager.add_and_start_clone(token=token, owner_id=user_id)
    if ok and info:
        uname = info.get("username") or "bot"
        text = (
            f"✦ <b>» ᴄʟᴏɴᴇ ᴅᴇᴘʟᴏʏᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ✅</b>\n\n"
            f"<blockquote>"
            f"• <b>ʙᴏᴛ:</b> @{esc(uname)}\n"
            f"• <b>ꜱᴛᴀᴛᴜꜱ:</b> 🟢 ᴏɴʟɪɴᴇ &amp; ʀᴇᴀᴅʏ\n"
            f"• ᴀᴅᴅ ɪᴛ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟꜱ/ɢʀᴏᴜᴘꜱ ᴀꜱ ᴀᴅᴍɪɴ!"
            f"</blockquote>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [make_btn("ᴍʏ ʙᴏᴛꜱ", callback_data="clone:list", style="primary")],
            ]
        )
    else:
        text = (
            f"✦ <b>» ᴄʟᴏɴᴇ ꜰᴀɪʟᴇᴅ ❗️</b>\n\n"
            f"<blockquote>{esc(msg_text)}</blockquote>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [make_btn("ᴛʀʏ ᴀɢᴀɪɴ", callback_data="clone:start", style="primary")],
            ]
        )

    try:
        await status_msg.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        await message.answer(text, parse_mode="HTML", reply_markup=kb)


# =============================================================================
# COMMANDS: /clone, /mybots, /pausebot, /removebot
# =============================================================================


@router.message(Command("clone"), F.chat.type == ChatType.PRIVATE)
async def cmd_clone(
    message: Message,
    command: CommandObject,
    bot: Bot,
    state: FSMContext,
) -> None:
    if not message.from_user or clone_manager.is_clone(bot.id):
        return

    user_id = message.from_user.id
    missing = await get_missing_fsub(bot, user_id)
    if missing:
        await send_fsub_prompt(message, missing)
        return

    token = (command.args or "").strip()
    if token:
        await state.clear()
        await _process_token(message, token)
        return

    current = await db.count_user_clones(user_id)
    await state.set_state(CloneState.waiting_for_token)
    await message.answer_photo(
        photo=db.get_random_photo("START"),
        caption=_clone_prompt_caption(user_id, current),
        parse_mode="HTML",
        reply_markup=_clone_cancel_kb(),
    )


@router.message(Command("mybots", "pausebot", "removebot"), F.chat.type == ChatType.PRIVATE)
async def cmd_mybots(message: Message, bot: Bot) -> None:
    if not message.from_user or clone_manager.is_clone(bot.id):
        return

    user_id = message.from_user.id
    missing = await get_missing_fsub(bot, user_id)
    if missing:
        await send_fsub_prompt(message, missing)
        return

    clones = await db.get_user_clones(user_id)
    caption, kb = _mybots_view(user_id, clones)
    await message.answer_photo(
        photo=db.get_random_photo("START"),
        caption=caption,
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.message(StateFilter(CloneState.waiting_for_token), F.chat.type == ChatType.PRIVATE, F.text)
async def handle_token_input(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text.startswith("/"):
        await state.clear()
        return

    await state.clear()
    await _process_token(message, text)


# =============================================================================
# CALLBACKS (0ms ACK + ZERO-FLICKER EDIT)
# =============================================================================


@router.callback_query(F.data == "clone:start")
async def cb_clone_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    user_id = callback.from_user.id
    current = await db.count_user_clones(user_id)
    await state.set_state(CloneState.waiting_for_token)
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo("START"),
        caption=_clone_prompt_caption(user_id, current),
        reply_markup=_clone_cancel_kb(),
    )


@router.callback_query(F.data == "clone:cancel")
async def cb_clone_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    await state.clear()
    if not callback.from_user or not callback.message:
        return

    clones = await db.get_user_clones(callback.from_user.id)
    caption, kb = _mybots_view(callback.from_user.id, clones)
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo("START"),
        caption=caption,
        reply_markup=kb,
    )


@router.callback_query(F.data == "clone:list")
async def cb_clone_list(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    clones = await db.get_user_clones(callback.from_user.id)
    caption, kb = _mybots_view(callback.from_user.id, clones)
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo("START"),
        caption=caption,
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("clone:toggle:"))
async def cb_clone_toggle(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    try:
        bot_id = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        return

    doc = await db.get_clone_by_id(bot_id)
    if not doc or (doc.get("owner_id") != callback.from_user.id and not config.is_admin(callback.from_user.id)):
        return

    if doc.get("paused"):
        await clone_manager.resume_clone(bot_id)
    else:
        await clone_manager.pause_clone(bot_id)

    clones = await db.get_user_clones(callback.from_user.id)
    caption, kb = _mybots_view(callback.from_user.id, clones)
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo("START"),
        caption=caption,
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("clone:remove:"))
async def cb_clone_remove(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return

    try:
        bot_id = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        return

    doc = await db.get_clone_by_id(bot_id)
    if not doc or (doc.get("owner_id") != callback.from_user.id and not config.is_admin(callback.from_user.id)):
        return

    await clone_manager.remove_clone(bot_id)

    clones = await db.get_user_clones(callback.from_user.id)
    caption, kb = _mybots_view(callback.from_user.id, clones)
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo("START"),
        caption=caption,
        reply_markup=kb,
    )
