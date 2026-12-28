import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from clone_manager import clone_manager
from database import ALL_AVAILABLE_EMOJIS, REACTION_TEMPLATES, db
from plugins.fsub import is_bot_admin
from ui_helper import (
    esc,
    make_btn,
    photo_pool_caption,
    photo_pool_keyboard,
    reaction_picker_caption,
    reaction_picker_keyboard,
    safe_edit_media,
    safe_send_photo_or_text,
    settings_caption,
    settings_keyboard,
)

logger = logging.getLogger(__name__)
router = Router(name="admin")


class AdminState(StatesGroup):
    adding_fsub = State()
    batch_photos = State()


# =============================================================================
# HELPERS
# =============================================================================


def _fsub_manage_view() -> tuple[str, InlineKeyboardMarkup]:
    channels = db.get_fsub_channels()
    rows: list[list[InlineKeyboardButton]] = []

    if not channels:
        caption = (
            "✦ <b>» ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ ᴍᴀɴᴀɢᴇʀ 📢</b>\n\n"
            "<blockquote>ɴᴏ ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ ᴄᴏɴꜰɪɢᴜʀᴇᴅ ʏᴇᴛ.</blockquote>"
        )
    else:
        lines = []
        for idx, ch in enumerate(channels, start=1):
            cid = ch["channel_id"]
            title = ch.get("title") or str(cid)
            lines.append(f"{idx}. <b>{esc(title)}</b> (<code>{cid}</code>)")
            rows.append([
                make_btn(
                    f"🗑 ʀᴇᴍᴏᴠᴇ {title[:18]}",
                    callback_data=f"admin:fsub_del:{cid}",
                    style="danger",
                )
            ])
        caption = (
            "✦ <b>» ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ ᴍᴀɴᴀɢᴇʀ 📢</b>\n\n"
            "<blockquote>" + "\n".join(lines) + "</blockquote>"
        )

    rows.append([
        make_btn("+ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ", callback_data="admin:fsub_add", style="primary"),
        make_btn("◁ ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
    ])
    return caption, InlineKeyboardMarkup(inline_keyboard=rows)


def _batch_upload_kb(count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn(
                    f"✅ ᴅᴏɴᴇ ({count} ǫᴜᴇᴜᴇᴅ)",
                    callback_data="admin:photo_done",
                    style="success",
                ),
                make_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="admin:photo_cancel", style="danger"),
            ]
        ]
    )


# =============================================================================
# COMMANDS: /addbots, /stats, /broadcast
# =============================================================================


@router.message(Command("addbots"), F.chat.type == ChatType.PRIVATE)
async def cmd_addbots(message: Message, bot: Bot) -> None:
    """Quick-Add Panel: direct channel-admin deep-link buttons for Main Bot + all active Workers."""
    if not message.from_user or clone_manager.is_clone(bot.id):
        return
    if not config.is_admin(message.from_user.id):
        return

    me = await bot.get_me()
    clones = await db.get_all_clones()
    active_clones = [
        c for c in clones
        if not c.get("paused") and c.get("username")
    ]

    rows: list[list[InlineKeyboardButton]] = []

    if me.username:
        rows.append([
            InlineKeyboardButton(
                text=f"⭐ ᴍᴀɪɴ: @{me.username}",
                url=f"https://t.me/{me.username}?startchannel&admin=post_messages",
            )
        ])

    worker_row: list[InlineKeyboardButton] = []
    for idx, c in enumerate(active_clones, start=1):
        uname = c["username"]
        dot = "🟢" if clone_manager.is_running(c["_id"]) else "🟡"
        worker_row.append(
            InlineKeyboardButton(
                text=f"{dot} #{idx} @{uname}",
                url=f"https://t.me/{uname}?startchannel&admin=post_messages",
            )
        )
        if len(worker_row) == 2:
            rows.append(worker_row)
            worker_row = []

    if worker_row:
        rows.append(worker_row)

    total_bots = (1 if me.username else 0) + len(active_clones)
    caption = (
        f"✦ <b>» ǫᴜɪᴄᴋ-ᴀᴅᴅ ʙᴏᴛꜱ ᴛᴏ ᴄʜᴀɴɴᴇʟ ⚡</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴛᴏᴛᴀʟ ʀᴇᴀᴅʏ:</b> <code>{total_bots}</code> (ᴍᴀɪɴ + {len(active_clones)} ᴡᴏʀᴋᴇʀꜱ)\n"
        f"❍ ᴛᴀᴘ ᴇᴀᴄʜ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ → ꜱᴇʟᴇᴄᴛ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ → <b>ᴀᴅᴅ ᴀꜱ ᴀᴅᴍɪɴ</b>."
        f"</blockquote>"
    )
    await message.answer(
        caption,
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
    )


@router.message(Command("stats"), F.chat.type == ChatType.PRIVATE)
async def cmd_stats(message: Message, bot: Bot) -> None:
    if not message.from_user or clone_manager.is_clone(bot.id):
        return
    if not config.is_admin(message.from_user.id):
        return

    stats = await db.get_stats()
    photo_count = db.get_photo_count()
    active_emojis = db.get_reaction_emojis()
    text = (
        f"✦ <b>» ʙᴏᴛ ꜱᴛᴀᴛɪꜱᴛɪᴄꜱ 📊</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴛᴏᴛᴀʟ ᴜꜱᴇʀꜱ:</b> <code>{stats['users']}</code>\n"
        f"❍ <b>ᴛᴏᴛᴀʟ ᴄʜᴀᴛꜱ/ᴄʜᴀɴɴᴇʟꜱ:</b> <code>{stats['chats']}</code>\n"
        f"❍ <b>ᴀᴄᴛɪᴠᴇ ᴄʟᴏɴᴇꜱ:</b> <code>{stats['active_clones']}/{stats['total_clones']}</code> "
        f"(<code>{clone_manager.active_count()}</code> ʀᴜɴɴɪɴɢ)\n"
        f"❍ <b>ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ:</b> <code>{stats['fsub_channels']}</code>\n"
        f"❍ <b>ɢʟᴏʙᴀʟ ᴘʜᴏᴛᴏꜱ:</b> <code>{photo_count}</code>\n"
        f"❍ <b>ʀᴇᴀᴄᴛɪᴏɴꜱ ({len(active_emojis)}):</b> {' '.join(active_emojis)}"
        f"</blockquote>"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("broadcast"), F.chat.type == ChatType.PRIVATE)
async def cmd_broadcast(message: Message, bot: Bot) -> None:
    if not message.from_user or clone_manager.is_clone(bot.id):
        return
    if not config.is_admin(message.from_user.id):
        return

    if not message.reply_to_message:
        await message.answer(
            "✦ <b>» ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴍᴇꜱꜱᴀɢᴇ ᴡɪᴛʜ <code>/broadcast</code> ᴛᴏ ꜱᴇɴᴅ ɪᴛ ᴛᴏ ᴀʟʟ ᴜꜱᴇʀꜱ.</b>",
            parse_mode="HTML",
        )
        return

    user_ids = await db.get_all_user_ids()
    if not user_ids:
        await message.answer("✦ <b>» ɴᴏ ᴜꜱᴇʀꜱ ꜰᴏᴜɴᴅ ɪɴ ᴅᴀᴛᴀʙᴀꜱᴇ.</b>", parse_mode="HTML")
        return

    status = await message.answer(
        f"✦ <b>» ʙʀᴏᴀᴅᴄᴀꜱᴛ ꜱᴛᴀʀᴛᴇᴅ ᴛᴏ <code>{len(user_ids)}</code> ᴜꜱᴇʀꜱ... ⚡</b>",
        parse_mode="HTML",
    )

    sent = 0
    blocked = 0
    failed = 0
    src = message.reply_to_message

    for uid in user_ids:
        try:
            await bot.copy_message(
                chat_id=uid,
                from_chat_id=src.chat.id,
                message_id=src.message_id,
            )
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(max(1, int(e.retry_after)) + 1)
            try:
                await bot.copy_message(
                    chat_id=uid,
                    from_chat_id=src.chat.id,
                    message_id=src.message_id,
                )
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            blocked += 1
            await db.remove_user(uid)
        except Exception:
            failed += 1

        await asyncio.sleep(0.05)

    summary = (
        f"✦ <b>» ʙʀᴏᴀᴅᴄᴀꜱᴛ ᴄᴏᴍᴘʟᴇᴛᴇ ✅</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴛᴏᴛᴀʟ:</b> <code>{len(user_ids)}</code>\n"
        f"❍ <b>ꜱᴇɴᴛ:</b> <code>{sent}</code>\n"
        f"❍ <b>ʙʟᴏᴄᴋᴇᴅ (ᴄʟᴇᴀɴᴇᴅ):</b> <code>{blocked}</code>\n"
        f"❍ <b>ꜰᴀɪʟᴇᴅ:</b> <code>{failed}</code>"
        f"</blockquote>"
    )
    try:
        await status.edit_text(summary, parse_mode="HTML")
    except Exception:
        await message.answer(summary, parse_mode="HTML")


# =============================================================================
# SETTINGS PANEL
# =============================================================================


@router.callback_query(F.data == "admin:settings")
async def cb_admin_settings(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.clear()
    stats = await db.get_stats()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=settings_caption(stats, db.get_photo_count(), db.get_reaction_emojis()),
        reply_markup=settings_keyboard(),
    )


# =============================================================================
# INTERACTIVE REACTION EMOJI PICKER
# =============================================================================


@router.callback_query(F.data == "admin:reactions")
async def cb_admin_reactions(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.clear()
    active = db.get_reaction_emojis()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=reaction_picker_caption(active),
        reply_markup=reaction_picker_keyboard(active),
    )


@router.callback_query(F.data.startswith("admin:react_toggle:"))
async def cb_admin_react_toggle(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    if not config.is_admin(callback.from_user.id):
        await callback.answer()
        return

    try:
        idx = int(callback.data.split(":")[2])
        emoji = ALL_AVAILABLE_EMOJIS[idx]
    except (IndexError, ValueError):
        await callback.answer()
        return

    changed, active = await db.toggle_reaction_emoji(emoji)
    if not changed:
        await callback.answer("At least 1 reaction emoji must stay ON!", show_alert=True)
        return

    await callback.answer(f"Updated {emoji}")
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=reaction_picker_caption(active),
        reply_markup=reaction_picker_keyboard(active),
    )


@router.callback_query(F.data.startswith("admin:react_tpl:"))
async def cb_admin_react_template(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    if not config.is_admin(callback.from_user.id):
        await callback.answer()
        return

    parts = callback.data.split(":")
    key = parts[2] if len(parts) > 2 else ""
    tpl = REACTION_TEMPLATES.get(key)
    if not tpl:
        await callback.answer("Template not found!", show_alert=True)
        return

    active = await db.set_reaction_emojis(tpl["emojis"])
    await callback.answer(f"Applied {tpl['label']}!")
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=reaction_picker_caption(active),
        reply_markup=reaction_picker_keyboard(active),
    )


@router.callback_query(F.data == "admin:react_reset")
async def cb_admin_react_reset(callback: CallbackQuery) -> None:
    await callback.answer("Reset to default reactions!")
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    active = await db.reset_reaction_emojis()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=reaction_picker_caption(active),
        reply_markup=reaction_picker_keyboard(active),
    )


# =============================================================================
# FSUB MANAGEMENT (WITH ADMIN CHECK)
# =============================================================================


@router.callback_query(F.data == "admin:fsub")
async def cb_admin_fsub(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.clear()
    caption, kb = _fsub_manage_view()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=caption,
        reply_markup=kb,
    )


@router.callback_query(F.data == "admin:fsub_add")
async def cb_admin_fsub_add(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.set_state(AdminState.adding_fsub)
    caption = (
        "✦ <b>» ᴀᴅᴅ ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟ 📢</b>\n\n"
        "<blockquote>"
        "1. ᴀᴅᴅ ᴛʜɪꜱ ʙᴏᴛ ᴀꜱ <b>ᴀᴅᴍɪɴ</b> ɪɴ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ.\n"
        "2. ꜱᴇɴᴅ ᴛʜᴇ ᴄʜᴀɴɴᴇʟ <b>ɪᴅ</b> (ᴇ.ɢ. <code>-1001234567890</code>) ᴏʀ <b>@username</b> ʜᴇʀᴇ."
        "</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[make_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="admin:fsub", style="danger")]]
    )
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=caption,
        reply_markup=kb,
    )


@router.message(StateFilter(AdminState.adding_fsub), F.chat.type == ChatType.PRIVATE, F.text)
async def handle_fsub_input(message: Message, bot: Bot, state: FSMContext) -> None:
    if not message.from_user or not config.is_admin(message.from_user.id):
        return

    raw = (message.text or "").strip()
    if raw.startswith("/"):
        await state.clear()
        return

    chat_ref: int | str = int(raw) if raw.lstrip("-").isdigit() else raw
    try:
        chat = await bot.get_chat(chat_ref)
        ok, err_msg = await is_bot_admin(bot, chat.id)
        if not ok:
            await message.answer(
                f"✦ <b>» ʙᴏᴛ ɪꜱ ɴᴏᴛ ᴀᴅᴍɪɴ ❗️</b>\n\n"
                f"<blockquote>{esc(err_msg)}</blockquote>",
                parse_mode="HTML",
            )
            return

        invite_link = chat.invite_link
        if not invite_link:
            if chat.username:
                invite_link = f"https://t.me/{chat.username}"
            else:
                link_obj = await bot.create_chat_invite_link(chat.id)
                invite_link = link_obj.invite_link

        await db.add_fsub_channel(
            channel_id=chat.id,
            title=chat.title or str(chat.id),
            invite_link=invite_link or config.MAIN_CHANNEL_URL,
        )
        await state.clear()
        caption, kb = _fsub_manage_view()
        await safe_send_photo_or_text(
            message=message,
            photo=db.get_random_photo(),
            caption=caption,
            reply_markup=kb,
        )
    except Exception as e:
        await message.answer(
            f"✦ <b>» ꜰᴀɪʟᴇᴅ ᴛᴏ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ❗️</b>\n\n"
            f"<blockquote>ᴍᴀᴋᴇ ꜱᴜʀᴇ ᴛʜᴇ ʙᴏᴛ ɪꜱ ᴀɴ ᴀᴅᴍɪɴ ᴛʜᴇʀᴇ.\n<code>{esc(e)}</code></blockquote>",
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("admin:fsub_del:"))
async def cb_admin_fsub_del(callback: CallbackQuery) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    try:
        cid = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        return

    await db.remove_fsub_channel(cid)
    caption, kb = _fsub_manage_view()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=caption,
        reply_markup=kb,
    )


# =============================================================================
# GLOBAL RANDOM PHOTOS POOL (BATCH UPLOADER + CLEAR POOL)
# =============================================================================


@router.callback_query(F.data == "admin:photos")
async def cb_admin_photos(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.clear()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=photo_pool_caption(db.get_photo_count()),
        reply_markup=photo_pool_keyboard(),
    )


@router.callback_query(F.data == "admin:photo_add")
async def cb_admin_photo_add(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.set_state(AdminState.batch_photos)
    await state.update_data(file_ids=[])

    caption = (
        "✦ <b>» ɢʟᴏʙᴀʟ ʙᴀᴛᴄʜ ᴘʜᴏᴛᴏ ᴜᴘʟᴏᴀᴅᴇʀ 🖼</b>\n\n"
        "<blockquote>"
        "ꜱᴇɴᴅ 1 ᴏʀ ᴍᴏʀᴇ ᴘʜᴏᴛᴏꜱ ɴᴏᴡ.\n"
        "ᴛᴀᴘ <b>✅ ᴅᴏɴᴇ</b> ᴡʜᴇɴ ꜰɪɴɪꜱʜᴇᴅ ᴛᴏ ꜱᴀᴠᴇ ᴛʜᴇᴍ ᴛᴏ ᴛʜᴇ ɢʟᴏʙᴀʟ ɴᴏ-ʀᴇᴘᴇᴀᴛ ᴘᴏᴏʟ."
        "</blockquote>"
    )
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=caption,
        reply_markup=_batch_upload_kb(0),
    )


@router.message(StateFilter(AdminState.batch_photos), F.chat.type == ChatType.PRIVATE, F.photo)
async def handle_batch_photo(message: Message, state: FSMContext) -> None:
    if not message.from_user or not config.is_admin(message.from_user.id):
        return

    data = await state.get_data()
    file_ids: list[str] = list(data.get("file_ids", []))
    file_ids.append(message.photo[-1].file_id)
    await state.update_data(file_ids=file_ids)

    await message.answer(
        f"✦ <b>» ǫᴜᴇᴜᴇᴅ <code>{len(file_ids)}</code> ᴘʜᴏᴛᴏ(ꜱ) ꜰᴏʀ ɢʟᴏʙᴀʟ ᴘᴏᴏʟ.</b>",
        parse_mode="HTML",
        reply_markup=_batch_upload_kb(len(file_ids)),
    )


@router.callback_query(F.data == "admin:photo_done")
async def cb_admin_photo_done(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer("Photos saved to Global Pool!")
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    data = await state.get_data()
    file_ids: list[str] = list(data.get("file_ids", []))
    await state.clear()

    if file_ids:
        await db.add_photos_to_pool(file_ids)

    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=photo_pool_caption(db.get_photo_count()),
        reply_markup=photo_pool_keyboard(),
    )


@router.callback_query(F.data == "admin:photo_cancel")
async def cb_admin_photo_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()  # 0ms instant ack
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await state.clear()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=photo_pool_caption(db.get_photo_count()),
        reply_markup=photo_pool_keyboard(),
    )


@router.callback_query(F.data == "admin:photo_clear")
async def cb_admin_photo_clear(callback: CallbackQuery) -> None:
    await callback.answer("Global photo pool cleared!")
    if not callback.from_user or not callback.message:
        return
    if not config.is_admin(callback.from_user.id):
        return

    await db.clear_photo_pool()
    await safe_edit_media(
        message=callback.message,
        photo=db.get_random_photo(),
        caption=photo_pool_caption(db.get_photo_count()),
        reply_markup=photo_pool_keyboard(),
    )
