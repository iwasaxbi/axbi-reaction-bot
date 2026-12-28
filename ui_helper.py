import asyncio
import html
import logging
from typing import Any, Coroutine, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

import config
from database import ALL_AVAILABLE_EMOJIS

logger = logging.getLogger(__name__)

# Strong-reference registry so GC never drops fire-and-forget tasks
background_tasks: set[asyncio.Task] = set()


def spawn_bg_task(coro: Coroutine) -> asyncio.Task:
    """Create a background task with a strong reference until completion."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


_SMALL_CAPS_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)


def sc(text: str) -> str:
    """Convert ASCII text to clean Small Caps."""
    return str(text).translate(_SMALL_CAPS_MAP)


def esc(text: Any) -> str:
    """Escape HTML special characters safely."""
    return html.escape(str(text or ""))


# =============================================================================
# NATIVE COLORED INLINE BUTTON BUILDER
# =============================================================================


def make_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Telegram Bot API native colored button builder.
    style: "success" (Green) | "primary" (Blue) | "danger" (Red) | None (Default)
    """
    kwargs: dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style

    try:
        return InlineKeyboardButton(**kwargs)
    except Exception:
        kwargs.pop("style", None)
        return InlineKeyboardButton(**kwargs)


# =============================================================================
# SAFE MESSAGE WRAPPERS (ZERO-FLICKER + AUTO TEXT FALLBACK)
# =============================================================================


async def safe_delete_message(
    bot: Bot,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not message_id:
        return False
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return True
    except (TelegramBadRequest, TelegramForbiddenError):
        return False
    except Exception as e:
        logger.warning("Unexpected delete error (%s/%s): %s", chat_id, message_id, e)
        return False


async def safe_send_photo_or_text(
    message: Message,
    photo: Optional[str],
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Optional[Message]:
    """Send photo first; if photo URL/file_id fails, fall back to HTML text immediately."""
    if photo:
        try:
            return await message.answer_photo(
                photo=photo,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
        except Exception as photo_err:
            logger.warning("send_photo failed (%s), falling back to text.", photo_err)

    try:
        return await message.answer(
            text=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.error("Fallback text send failed: %s", e)
        return None


async def safe_edit_text(
    message: Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Optional[Message]:
    try:
        return await message.edit_text(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return message
        return None
    except TelegramForbiddenError:
        return None
    except Exception as e:
        logger.warning("Unexpected edit_text error: %s", e)
        return None


async def safe_edit_caption(
    message: Message,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Optional[Message]:
    """Fastest zero-flicker in-place edit when the banner photo stays the same."""
    try:
        return await message.edit_caption(
            caption=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return message
        return None
    except TelegramForbiddenError:
        return None
    except Exception as e:
        logger.warning("Unexpected edit_caption error: %s", e)
        return None


async def safe_edit_media(
    message: Message,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Optional[Message]:
    """Zero-flicker in-place photo swap; cleanly falls back to edit_text if needed."""
    if message.photo and photo:
        media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
        try:
            return await message.edit_media(media=media, reply_markup=reply_markup)
        except TelegramBadRequest as e:
            if "not modified" in str(e).lower():
                return message
            logger.warning("edit_media failed (%s), trying edit_caption.", e)
            edited = await safe_edit_caption(message, caption, reply_markup)
            if edited is not None:
                return edited
        except TelegramForbiddenError:
            return None
        except Exception as e:
            logger.warning("Unexpected edit_media error: %s", e)
    else:
        edited = await safe_edit_text(message, caption, reply_markup)
        if edited is not None:
            return edited

    return await safe_send_photo_or_text(message, photo, caption, reply_markup)


# =============================================================================
# CAPTIONS (SS-MATCHED MULTI-BLOCKQUOTE + SMALL CAPS)
# =============================================================================


def start_caption(first_name: str, bot_name: str, is_clone: bool = False) -> str:
    safe_user = esc(sc(first_name or "USER"))
    safe_bot = esc(sc(bot_name))
    clone_line = (
        ""
        if is_clone
        else "• <b>ᴄʟᴏɴᴇ ᴇɴɢɪɴᴇ:</b> ᴜꜱᴇ <code>/clone</code> ᴛᴏ ᴅᴇᴘʟᴏʏ ʏᴏᴜʀ ᴏᴡɴ ʙᴏᴛ ɪɴ ꜱᴇᴄᴏɴᴅꜱ.\n"
    )
    return (
        f"<blockquote>"
        f"❍ ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ <b>{safe_bot}</b> ꜱᴏ ʏᴏᴜ ꜰɪɴᴀʟʟʏ ꜱᴛᴀʀᴛᴇᴅ ᴍᴇ, <b><i>{safe_user}</i></b> ."
        f"</blockquote>\n\n"
        f"<blockquote>"
        f"❍ <b>ʟɪꜱᴛᴇɴ ᴄᴀʀᴇꜰᴜʟʟʏ:</b>\n"
        f"• <b>ᴘʀɪᴠᴀᴛᴇ ᴄʜᴀᴛ:</b> ɪ ʀᴇᴀᴄᴛ ᴛᴏ ʏᴏᴜʀ ᴍᴇꜱꜱᴀɢᴇꜱ. ᴄᴏɴꜱɪᴅᴇʀ ɪᴛ ᴀ ꜰᴀᴠᴏʀ.\n"
        f"• <b>ɢʀᴏᴜᴘꜱ &amp; ᴄʜᴀɴɴᴇʟꜱ:</b> ᴀᴅᴅ ᴍᴇ ᴀɴᴅ ɪ'ʟʟ ʙᴇꜱᴛᴏᴡ ꜰɪᴛᴛɪɴɢ ʀᴇᴀᴄᴛɪᴏɴꜱ ᴡʜᴇɴ ᴛʜᴇ ᴍᴏᴍᴇɴᴛ ꜱᴛʀɪᴋᴇꜱ.\n"
        f"{clone_line.rstrip()}"
        f"</blockquote>\n\n"
        f"<blockquote>"
        f"❍ ᴜꜱᴇ ᴛʜᴇ ʙᴜᴛᴛᴏɴꜱ ʙᴇʟᴏᴡ. ᴀɴᴅ ᴅᴏɴ'ᴛ ᴍᴀᴋᴇ ᴍᴇ ʀᴇᴘᴇᴀᴛ ᴍʏꜱᴇʟꜰ."
        f"</blockquote>"
    )


def help_caption() -> str:
    return (
        f"<blockquote>"
        f"❍ <b>ʜᴇʟᴘ &amp; ᴄᴏᴍᴍᴀɴᴅꜱ ⚡</b>"
        f"</blockquote>\n\n"
        f"<blockquote>"
        f"<b>1. ᴀᴜᴛᴏ-ʀᴇᴀᴄᴛɪᴏɴꜱ:</b>\n"
        f"• ᴀᴅᴅ ᴍᴇ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ ᴏʀ ɢʀᴏᴜᴘ ᴀꜱ ᴀᴅᴍɪɴ.\n"
        f"• ɪ ᴡɪʟʟ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ʀᴇᴀᴄᴛ ᴛᴏ ᴇᴠᴇʀʏ ɴᴇᴡ ᴘᴏꜱᴛ (5–45ꜱ ɴᴀᴛᴜʀᴀʟ ᴅᴇʟᴀʏ ɪɴ ᴄʜᴀɴɴᴇʟꜱ).\n\n"
        f"<b>2. ᴍᴜʟᴛɪ-ʙᴏᴛ ᴄʟᴏɴɪɴɢ:</b>\n"
        f"• <code>/clone &lt;token&gt;</code> — ᴅᴇᴘʟᴏʏ ʏᴏᴜʀ ᴏᴡɴ ʙᴏᴛ (ᴍᴀx {config.MAX_USER_CLONES})\n"
        f"• <code>/mybots</code> — ᴍᴀɴᴀɢᴇ ʏᴏᴜʀ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ\n"
        f"• <code>/pausebot</code> — ᴘᴀᴜꜱᴇ / ʀᴇꜱᴜᴍᴇ ᴀ ᴄʟᴏɴᴇ\n"
        f"• <code>/removebot</code> — ꜱᴛᴏᴘ &amp; ᴅᴇʟᴇᴛᴇ ᴀ ᴄʟᴏɴᴇ"
        f"</blockquote>"
    )


def about_caption(bot_name: str, active_emojis: Optional[list[str]] = None) -> str:
    emojis_str = " ".join((active_emojis or config.DEFAULT_EMOJIS)[:10])
    return (
        f"🦊 <b>{esc(sc(bot_name))}</b> ᴄʀᴀꜰᴛᴇᴅ ᴜꜱɪɴɢ <b>ᴘʏᴛʜᴏɴ &amp; ᴀɪᴏɢʀᴀᴍ 3.x</b> "
        f"— ᴘᴏᴡᴇʀᴇᴅ ʙʏ <b>ᴍᴏɴɢᴏᴅʙ + ʀᴀᴍ ᴄᴀᴄʜᴇ</b>.\n\n"
        f"ʜᴍᴘʜ... ɴ-ɴᴏᴛ ᴛʜᴀᴛ ɪ ᴄᴀʀᴇ ɪꜰ ʏᴏᴜ ʀᴇᴀᴅ ᴛʜɪꜱ ꜰᴀʀ.\n\n"
        f"❍ <b>ᴠᴇʀꜱɪᴏɴ:</b> <code>v2.0.0</code>\n"
        f"❍ <b>ᴜᴘᴅᴀᴛᴇ ᴄʜᴀɴɴᴇʟ:</b> <a href=\"{esc(config.MAIN_CHANNEL_URL)}\">ᴀxʙɪ ᴏꜰꜰɪᴄɪᴀʟ</a>\n"
        f"❍ <b>ᴀᴄᴛɪᴠᴇ ʀᴇᴀᴄᴛɪᴏɴꜱ:</b> {emojis_str}\n\n"
        f"<b>ʙᴏᴛ ᴄʀᴇᴅɪᴛꜱ</b>\n"
        f"❍ <b>ᴅᴇᴠᴇʟᴏᴘᴇʀ:</b> <code>@proaxbi</code>"
    )


def fsub_caption(first_name: str) -> str:
    return (
        f"✦ <b>» ʜᴇʏ!!, ~ {esc(first_name)} 🕊🥀 "
        f"~ʏᴏᴜ ɴᴇᴇᴅ ᴛᴏ ᴊᴏɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟs ᴛᴏ ᴜsᴇ ᴍᴇ... ❗️</b>"
    )


def settings_caption(
    stats: dict[str, int],
    photo_count: int,
    active_emojis: list[str],
) -> str:
    return (
        f"✦ <b>» ᴀᴅᴍɪɴ ꜱᴇᴛᴛɪɴɢꜱ ᴘᴀɴᴇʟ ⚙️</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴜꜱᴇʀꜱ:</b> <code>{stats.get('users', 0)}</code>\n"
        f"❍ <b>ᴄʜᴀᴛꜱ:</b> <code>{stats.get('chats', 0)}</code>\n"
        f"❍ <b>ᴄʟᴏɴᴇꜱ:</b> <code>{stats.get('active_clones', 0)}/{stats.get('total_clones', 0)}</code> ᴀᴄᴛɪᴠᴇ\n"
        f"❍ <b>ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ:</b> <code>{stats.get('fsub_channels', 0)}</code>\n"
        f"❍ <b>ɢʟᴏʙᴀʟ ᴘʜᴏᴛᴏꜱ:</b> <code>{photo_count}</code>\n"
        f"❍ <b>ʀᴇᴀᴄᴛɪᴏɴꜱ ({len(active_emojis)}):</b> {' '.join(active_emojis)}"
        f"</blockquote>"
    )


def photo_pool_caption(photo_count: int) -> str:
    return (
        f"✦ <b>» ɢʟᴏʙᴀʟ ʀᴀɴᴅᴏᴍ ᴘʜᴏᴛᴏꜱ ᴘᴏᴏʟ 🖼</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴛᴏᴛᴀʟ ꜱᴀᴠᴇᴅ ᴘʜᴏᴛᴏꜱ:</b> <code>{photo_count}</code>\n\n"
        f"ᴇᴠᴇʀʏ ᴍᴇɴᴜ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ʀᴏᴛᴀᴛᴇꜱ ᴛʜʀᴏᴜɢʜ ᴛʜɪꜱ ᴘᴏᴏʟ ᴡɪᴛʜ <b>ᴢᴇʀᴏ ʀᴇᴘᴇᴀᴛꜱ</b> ᴜɴᴛɪʟ ᴀʟʟ ᴘʜᴏᴛᴏꜱ ᴀʀᴇ ꜱʜᴏᴡɴ."
        f"</blockquote>"
    )


def reaction_picker_caption(active_emojis: list[str]) -> str:
    return (
        f"✦ <b>» ʀᴇᴀᴄᴛɪᴏɴ ᴇᴍᴏᴊɪ ᴘɪᴄᴋᴇʀ 🎭</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴀᴄᴛɪᴠᴇ ({len(active_emojis)}):</b> {' '.join(active_emojis)}\n\n"
        f"ᴛᴀᴘ ᴀɴʏ ᴇᴍᴏᴊɪ ʙᴇʟᴏᴡ ᴛᴏ ᴛᴏɢɢʟᴇ <b>✅ ᴏɴ / ❌ ᴏꜰꜰ</b>.\n"
        f"ᴄʜᴀɴɢᴇꜱ ᴀᴘᴘʟʏ ɪɴꜱᴛᴀɴᴛʟʏ ᴛᴏ ᴛʜᴇ ᴍᴀɪɴ ʙᴏᴛ &amp; ᴀʟʟ ᴄʟᴏɴᴇꜱ."
        f"</blockquote>"
    )


# =============================================================================
# KEYBOARDS (SS-MATCHED GREEN / BLUE / RED + 2-COL DEFAULT FSUB)
# =============================================================================


def start_keyboard(
    bot_username: str,
    is_admin_user: bool = False,
    is_clone: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            make_btn(
                "▸ ᴜᴘᴅᴀᴛᴇꜱ ᴀɴᴅ ꜱᴜᴘᴘᴏʀᴛ",
                url=config.MAIN_CHANNEL_URL,
                style="success",
            ),
        ],
        [
            make_btn(
                "+ ᴀᴅᴅ ᴛᴏ ᴄʜᴀɴɴᴇʟ",
                url=f"https://t.me/{bot_username}?startchannel=true&admin=post_messages+edit_messages",
                style="success",
            ),
            make_btn(
                "ᴀᴅᴅ ᴛᴏ ɢʀᴏᴜᴘ +",
                url=f"https://t.me/{bot_username}?startgroup=true",
                style="success",
            ),
        ],
        [
            make_btn("❍ ʜᴇʟᴘ", callback_data="nav:help", style="primary"),
            make_btn("❍ ᴀʙᴏᴜᴛ", callback_data="nav:about", style="primary"),
        ],
    ]

    if not is_clone:
        rows.append([
            make_btn("❍ ᴄʟᴏɴᴇ ʙᴏᴛ", callback_data="clone:start", style="primary"),
            make_btn("❍ ᴍʏ ʙᴏᴛꜱ", callback_data="clone:list", style="primary"),
        ])

    if is_admin_user and not is_clone:
        rows.append([
            make_btn("⚙ ꜱᴇᴛᴛɪɴɢꜱ", callback_data="admin:settings", style="danger"),
            make_btn("✴ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ ✨", callback_data="nav:close", style="danger"),
        ])
    else:
        rows.append([
            make_btn("✴ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ ✨", callback_data="nav:close", style="danger"),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def about_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("❍ ᴜᴘᴅᴀᴛᴇꜱ", url=config.MAIN_CHANNEL_URL, style="success"),
                make_btn("❍ ꜱᴜᴘᴘᴏʀᴛ", url=config.MAIN_CHANNEL_URL, style="success"),
            ],
            [
                make_btn("◁ ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("ᴄʟᴏꜱᴇ ✕", callback_data="nav:close", style="danger"),
            ],
        ]
    )


def back_keyboard(target: str = "nav:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("◁ ʙᴀᴄᴋ", callback_data=target, style="primary"),
                make_btn("ᴄʟᴏꜱᴇ ✕", callback_data="nav:close", style="danger"),
            ]
        ]
    )


def fsub_keyboard(missing_channels: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    # 2-column grid with DEFAULT style for FSub join buttons
    row: list[InlineKeyboardButton] = []
    for idx, ch in enumerate(missing_channels, start=1):
        link = ch.get("invite_link") or config.MAIN_CHANNEL_URL
        row.append(make_btn(f"✦ ᴊᴏɪɴ {idx}", url=link))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    rows.append([
        make_btn("↻ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ", callback_data="fsub:verify", style="primary"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("🎭 ʀᴇᴀᴄᴛɪᴏɴ ᴇᴍᴏᴊɪꜱ", callback_data="admin:reactions", style="primary"),
                make_btn("🖼 ᴘʜᴏᴛᴏꜱ ᴘᴏᴏʟ", callback_data="admin:photos", style="primary"),
            ],
            [
                make_btn("📢 ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ", callback_data="admin:fsub", style="primary"),
            ],
            [
                make_btn("◁ ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("ᴄʟᴏꜱᴇ ✕", callback_data="nav:close", style="danger"),
            ],
        ]
    )


def photo_pool_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("+ ᴀᴅᴅ ᴘʜᴏᴛᴏꜱ", callback_data="admin:photo_add", style="primary"),
                make_btn("🗑 ᴄʟᴇᴀʀ ᴘᴏᴏʟ", callback_data="admin:photo_clear", style="danger"),
            ],
            [
                make_btn("◁ ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
            ],
        ]
    )


def reaction_picker_keyboard(active_emojis: list[str]) -> InlineKeyboardMarkup:
    active_set = set(active_emojis)
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []

    for idx, emoji in enumerate(ALL_AVAILABLE_EMOJIS):
        is_on = emoji in active_set
        label = f"✅ {emoji}" if is_on else f"❌ {emoji}"
        style = "success" if is_on else None
        row.append(make_btn(label, callback_data=f"admin:react_toggle:{idx}", style=style))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    rows.append([
        make_btn("↻ ʀᴇꜱᴇᴛ ᴅᴇꜰᴀᴜʟᴛ", callback_data="admin:react_reset", style="danger"),
        make_btn("◁ ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# =============================================================================
# TELEGRAM MENU COMMANDS SYNC (USER + ADMIN SCOPES)
# =============================================================================

USER_BOT_COMMANDS = [
    BotCommand(command="start", description="check i am alive or dead!"),
    BotCommand(command="clone", description="clone your own bot (Max 5)"),
    BotCommand(command="mybots", description="see your all clone bots"),
    BotCommand(command="pausebot", description="to pause your clone bot"),
    BotCommand(command="removebot", description="delete your cloned bot"),
]

ADMIN_BOT_COMMANDS = [
    *USER_BOT_COMMANDS,
    BotCommand(command="addbots", description="quick-add all bots to a channel"),
    BotCommand(command="react", description="react to existing channel posts"),
    BotCommand(command="stats", description="view bot statistics"),
    BotCommand(command="broadcast", description="reply to broadcast to all users"),
]


async def sync_bot_commands(bot: Bot) -> None:
    """Force-refresh default user commands and admin-specific commands."""
    try:
        await bot.delete_my_commands(scope=BotCommandScopeDefault())
        await bot.set_my_commands(USER_BOT_COMMANDS, scope=BotCommandScopeDefault())
    except Exception as e:
        logger.warning("Failed to sync default commands: %s", e)

    for admin_id in config.ADMIN_IDS:
        scope = BotCommandScopeChat(chat_id=admin_id)
        try:
            await bot.delete_my_commands(scope=scope)
            await bot.set_my_commands(ADMIN_BOT_COMMANDS, scope=scope)
        except Exception as e:
            logger.debug("Failed to sync admin commands for %s: %s", admin_id, e)
