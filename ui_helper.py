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
from database import ALL_AVAILABLE_EMOJIS, REACTION_TEMPLATES

logger = logging.getLogger(__name__)

# Strong-reference registry so GC never drops fire-and-forget tasks
background_tasks: set[asyncio.Task] = set()

CREDITS_LINE = 'ᴍᴀɪɴᴛᴀɪɴᴇᴅ ʙʏ <a href="https://t.me/proaxbi">@ᴘʀᴏᴀxʙɪ</a>.'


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


def _short_bot_name(bot_name: str) -> str:
    """Keep only the clean name before '|' for single-line menu headers."""
    return (bot_name or "").split("|")[0].strip() or str(bot_name or "")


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
    style: "primary" (Blue) | "danger" (Red) | None (Default)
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
# CAPTIONS (EXACT FATE LOOK • MINIMAL MONOCHROME • CLICKABLE @PROAXBI)
# =============================================================================


def start_caption(first_name: str, bot_name: str, is_clone: bool = False) -> str:
    safe_bot = esc(sc(_short_bot_name(bot_name)))
    body = (
        "ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ᴛʜᴇ ᴀᴜᴛᴏ ʀᴇᴀᴄᴛɪᴏɴ ʙᴏᴛ,\n"
        "ᴀᴅᴅ ᴍᴇ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟꜱ ᴏʀ ɢʀᴏᴜᴘꜱ\n"
        "ꜰᴏʀ ɪɴꜱᴛᴀɴᴛ ᴏʀɢᴀɴɪᴄ ʀᴇᴀᴄᴛɪᴏɴꜱ.."
        if is_clone
        else (
            "ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ᴛʜᴇ ᴀᴜᴛᴏ ʀᴇᴀᴄᴛɪᴏɴ ʙᴏᴛ,\n"
            "ᴀᴅᴅ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟꜱ ᴀɴᴅ ᴄʟᴏɴᴇ ꜰʀᴇᴇ\n"
            "ᴡᴏʀᴋᴇʀ ʙᴏᴛꜱ ɪɴ ꜱᴇᴄᴏɴᴅꜱ.."
        )
    )
    return (
        f"<blockquote><b>⊃ ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ {safe_bot}</b></blockquote>\n"
        f"<blockquote>{body}</blockquote>"
    )


def add_bot_caption(bot_name: str) -> str:
    safe_bot = esc(sc(bot_name))
    return (
        f"<blockquote><b>⊃ ᴀᴅᴅ {safe_bot}</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ ᴛᴀᴘ ᴀ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ ᴛᴏ ᴀᴅᴅ ᴛʜɪꜱ ʙᴏᴛ ᴅɪʀᴇᴄᴛʟʏ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ ᴏʀ ɢʀᴏᴜᴘ ᴀꜱ ᴀᴅᴍɪɴ.\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def help_caption() -> str:
    return (
        f"<blockquote><b>⊃ ʜᴏᴡ ᴛᴏ ᴜꜱᴇ</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ <b>ꜱᴛᴇᴘ 1 — ᴀᴅᴅ ᴛᴏ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ</b>\n"
        f"ᴛᴀᴘ <b>+ ᴀᴅᴅ ʙᴏᴛ</b> ᴏɴ ᴛʜᴇ ʜᴏᴍᴇ ᴍᴇɴᴜ, ꜱᴇʟᴇᴄᴛ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ ᴏʀ ɢʀᴏᴜᴘ, ᴀɴᴅ ɢʀᴀɴᴛ ᴀᴅᴍɪɴ ʀɪɢʜᴛꜱ.\n\n"
        f"◉ <b>ꜱᴛᴇᴘ 2 — ᴇɴᴀʙʟᴇ ʀᴇᴀᴄᴛɪᴏɴꜱ</b>\n"
        f"ᴏᴘᴇɴ ᴄʜᴀɴɴᴇʟ ꜱᴇᴛᴛɪɴɢꜱ → <b>ʀᴇᴀᴄᴛɪᴏɴꜱ</b> → ᴛᴜʀɴ <b>ᴀʟʟ ʀᴇᴀᴄᴛɪᴏɴꜱ</b> ᴏɴ.\n\n"
        f"◉ <b>ꜱᴛᴇᴘ 3 — ᴄʟᴏɴᴇ ᴡᴏʀᴋᴇʀ ʙᴏᴛꜱ</b>\n"
        f"ᴛᴀᴘ <b>▸ ᴄʟᴏɴᴇ &amp; ʙᴏᴛꜱ</b> ᴏʀ ꜱᴇɴᴅ <code>/clone &lt;token&gt;</code> ꜰʀᴏᴍ @ʙᴏᴛꜰᴀᴛʜᴇʀ (ᴜᴘ ᴛᴏ {config.MAX_USER_CLONES} ꜰʀᴇᴇ ʙᴏᴛꜱ) ꜰᴏʀ ᴍᴜʟᴛɪᴘʟᴇ ᴏʀɢᴀɴɪᴄ ʀᴇᴀᴄᴛɪᴏɴꜱ.\n\n"
        f"◉ <b>ᴄᴏᴍᴍᴀɴᴅꜱ</b>\n"
        f"• <code>/clone</code> — ᴅᴇᴘʟᴏʏ ᴀ ɴᴇᴡ ᴡᴏʀᴋᴇʀ ʙᴏᴛ\n"
        f"• <code>/mybots</code> — ᴍᴀɴᴀɢᴇ ʏᴏᴜʀ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ\n"
        f"• <code>/pausebot</code> — ᴘᴀᴜꜱᴇ ᴏʀ ʀᴇꜱᴜᴍᴇ ᴀ ʙᴏᴛ\n"
        f"• <code>/removebot</code> — ᴅᴇʟᴇᴛᴇ ᴀ ᴄʟᴏɴᴇᴅ ʙᴏᴛ\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def about_caption(bot_name: str, active_emojis: Optional[list[str]] = None) -> str:
    safe_bot = esc(sc(bot_name))
    emojis_str = " ".join((active_emojis or config.DEFAULT_EMOJIS)[:10])
    return (
        f"<blockquote><b>⊃ ᴀʙᴏᴜᴛ {safe_bot}</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ ᴀᴜᴛᴏᴍᴀᴛᴇᴅ ᴏʀɢᴀɴɪᴄ ʀᴇᴀᴄᴛɪᴏɴ &amp; ᴍᴜʟᴛɪ-ʙᴏᴛ ᴄʟᴏɴᴇ ᴇɴɢɪɴᴇ ꜰᴏʀ ᴛᴇʟᴇɢʀᴀᴍ ᴄʜᴀɴɴᴇʟꜱ ᴀɴᴅ ɢʀᴏᴜᴘꜱ.\n\n"
        f"• <b>ᴠᴇʀꜱɪᴏɴ:</b> <code>v2.0.0</code>\n"
        f"• <b>ꜱᴛᴀᴄᴋ:</b> ᴘʏᴛʜᴏɴ • ᴀɪᴏɢʀᴀᴍ 3 • ᴍᴏɴɢᴏᴅʙ\n"
        f"• <b>ʀᴇᴀᴄᴛɪᴏɴꜱ:</b> {emojis_str}\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def fsub_caption(first_name: str) -> str:
    return (
        f"<blockquote><b>⊃ ᴀᴄᴄᴇꜱꜱ ʀᴇǫᴜɪʀᴇᴅ</b></blockquote>\n"
        f"<blockquote>"
        f"◉ ʜᴇʏ <b>{esc(sc(first_name or 'USER'))}</b>, ᴊᴏɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟ(ꜱ) ʙᴇʟᴏᴡ ᴛᴏ ᴜɴʟᴏᴄᴋ ᴛʜɪꜱ ʙᴏᴛ.\n"
        f"ᴀꜰᴛᴇʀ ᴊᴏɪɴɪɴɢ, ᴛᴀᴘ <b>↻ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ</b>.\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def settings_caption(
    stats: dict[str, int],
    photo_count: int,
    active_emojis: list[str],
) -> str:
    return (
        f"<blockquote><b>⊃ ᴀᴅᴍɪɴ ꜱᴇᴛᴛɪɴɢꜱ</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ <b>ᴜꜱᴇʀꜱ:</b> <code>{stats.get('users', 0)}</code>\n"
        f"◉ <b>ᴄʜᴀᴛꜱ:</b> <code>{stats.get('chats', 0)}</code>\n"
        f"◉ <b>ᴄʟᴏɴᴇꜱ:</b> <code>{stats.get('active_clones', 0)}/{stats.get('total_clones', 0)}</code> ᴀᴄᴛɪᴠᴇ\n"
        f"◉ <b>ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ:</b> <code>{stats.get('fsub_channels', 0)}</code>\n"
        f"◉ <b>ᴘʜᴏᴛᴏ ᴘᴏᴏʟ:</b> <code>{photo_count}</code>\n"
        f"◉ <b>ʀᴇᴀᴄᴛɪᴏɴꜱ ({len(active_emojis)}):</b> {' '.join(active_emojis)}\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def photo_pool_caption(photo_count: int) -> str:
    return (
        f"<blockquote><b>⊃ ᴘʜᴏᴛᴏ ᴘᴏᴏʟ</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ <b>ᴛᴏᴛᴀʟ ꜱᴀᴠᴇᴅ:</b> <code>{photo_count}</code>\n\n"
        f"ᴛᴀᴘ <b>+ ᴀᴅᴅ ᴘʜᴏᴛᴏꜱ</b> ᴛᴏ ᴜᴘʟᴏᴀᴅ ɴᴇᴡ ʙᴀɴɴᴇʀꜱ. ᴍᴇɴᴜꜱ ʀᴏᴛᴀᴛᴇ ᴛʜʀᴏᴜɢʜ ᴛʜɪꜱ ᴘᴏᴏʟ ᴡɪᴛʜ ᴢᴇʀᴏ ʀᴇᴘᴇᴀᴛꜱ.\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


def reaction_picker_caption(active_emojis: list[str]) -> str:
    return (
        f"<blockquote><b>⊃ ʀᴇᴀᴄᴛɪᴏɴ ᴇᴍᴏᴊɪꜱ</b></blockquote>\n"
        f"<blockquote expandable>"
        f"◉ <b>ᴀᴄᴛɪᴠᴇ ({len(active_emojis)}):</b> {' '.join(active_emojis)}\n\n"
        f"ᴛᴀᴘ ᴀɴʏ ᴇᴍᴏᴊɪ ʙᴇʟᴏᴡ ᴛᴏ ᴛᴏɢɢʟᴇ ᴏɴ / ᴏꜰꜰ. ᴄʜᴀɴɢᴇꜱ ᴀᴘᴘʟʏ ɪɴꜱᴛᴀɴᴛʟʏ ᴛᴏ ᴛʜᴇ ᴍᴀɪɴ ʙᴏᴛ &amp; ᴀʟʟ ᴄʟᴏɴᴇꜱ.\n\n"
        f"{CREDITS_LINE}"
        f"</blockquote>"
    )


# =============================================================================
# KEYBOARDS (FATE BLUE STYLE • NO GREEN • NO CLOSE BUTTONS)
# =============================================================================


def start_keyboard(
    bot_username: str,
    is_admin_user: bool = False,
    is_clone: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    if is_clone:
        rows.append([
            make_btn("+ ᴀᴅᴅ ʙᴏᴛ", callback_data="nav:addbot", style="primary"),
        ])
    else:
        rows.append([
            make_btn("+ ᴀᴅᴅ ʙᴏᴛ", callback_data="nav:addbot", style="primary"),
            make_btn("▸ ᴄʟᴏɴᴇ & ʙᴏᴛꜱ", callback_data="clone:list", style="primary"),
        ])

    rows.append([
        make_btn("ℹ ᴀʙᴏᴜᴛ", callback_data="nav:about", style="primary"),
        make_btn("? ʜᴇʟᴘ", callback_data="nav:help", style="primary"),
    ])

    if is_admin_user and not is_clone:
        rows.append([
            make_btn("⚙ ꜱᴇᴛᴛɪɴɢꜱ", callback_data="admin:settings", style="primary"),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def add_bot_keyboard(bot_username: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn(
                    "+ ᴀᴅᴅ ᴛᴏ ᴄʜᴀɴɴᴇʟ",
                    url=f"https://t.me/{bot_username}?startchannel=true&admin=post_messages+edit_messages",
                    style="primary",
                ),
                make_btn(
                    "+ ᴀᴅᴅ ᴛᴏ ɢʀᴏᴜᴘ",
                    url=f"https://t.me/{bot_username}?startgroup=true",
                    style="primary",
                ),
            ],
            [
                make_btn("• ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("• ʜᴏᴍᴇ", callback_data="nav:home", style="primary"),
            ],
        ]
    )


def about_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("▸ ᴜᴘᴅᴀᴛᴇꜱ", url=config.MAIN_CHANNEL_URL, style="primary"),
            ],
            [
                make_btn("• ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("• ʜᴏᴍᴇ", callback_data="nav:home", style="primary"),
            ],
        ]
    )


def back_keyboard(target: str = "nav:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("• ʙᴀᴄᴋ", callback_data=target, style="primary"),
                make_btn("• ʜᴏᴍᴇ", callback_data="nav:home", style="primary"),
            ]
        ]
    )


def fsub_keyboard(missing_channels: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    # 2-column grid with DEFAULT style for FSub join buttons
    row: list[InlineKeyboardButton] = []
    for idx, ch in enumerate(missing_channels, start=1):
        link = ch.get("invite_link") or config.MAIN_CHANNEL_URL
        row.append(make_btn(f"▸ ᴊᴏɪɴ {idx}", url=link))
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
                make_btn("▸ ʀᴇᴀᴄᴛɪᴏɴ ᴇᴍᴏᴊɪꜱ", callback_data="admin:reactions", style="primary"),
                make_btn("▸ ᴘʜᴏᴛᴏ ᴘᴏᴏʟ", callback_data="admin:photos", style="primary"),
            ],
            [
                make_btn("▸ ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ", callback_data="admin:fsub", style="primary"),
            ],
            [
                make_btn("• ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("• ʜᴏᴍᴇ", callback_data="nav:home", style="primary"),
            ],
        ]
    )


def photo_pool_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("+ ᴀᴅᴅ ᴘʜᴏᴛᴏꜱ", callback_data="admin:photo_add", style="primary"),
                make_btn("• ᴄʟᴇᴀʀ ᴘᴏᴏʟ", callback_data="admin:photo_clear", style="danger"),
            ],
            [
                make_btn("• ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
                make_btn("• ʜᴏᴍᴇ", callback_data="nav:home", style="primary"),
            ],
        ]
    )


def reaction_picker_keyboard(active_emojis: list[str]) -> InlineKeyboardMarkup:
    active_set = set(active_emojis)
    rows: list[list[InlineKeyboardButton]] = []

    # 1-Tap Reaction Templates
    tpl_row: list[InlineKeyboardButton] = []
    for key, tpl in REACTION_TEMPLATES.items():
        tpl_row.append(
            make_btn(f"▸ {tpl['label']}", callback_data=f"admin:react_tpl:{key}", style="primary")
        )
    if tpl_row:
        rows.append(tpl_row)

    # 5-column emoji grid (61 emojis)
    row: list[InlineKeyboardButton] = []
    for idx, emoji in enumerate(ALL_AVAILABLE_EMOJIS):
        is_on = emoji in active_set
        label = f"● {emoji}" if is_on else f"○ {emoji}"
        style = "primary" if is_on else None
        row.append(make_btn(label, callback_data=f"admin:react_toggle:{idx}", style=style))
        if len(row) == 5:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    rows.append([
        make_btn("↻ ʀᴇꜱᴇᴛ ᴅᴇꜰᴀᴜʟᴛ", callback_data="admin:react_reset", style="danger"),
        make_btn("• ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# =============================================================================
# TELEGRAM MENU COMMANDS SYNC (USER + ADMIN SCOPES)
# =============================================================================

USER_BOT_COMMANDS = [
    BotCommand(command="start", description="open main menu"),
    BotCommand(command="clone", description="clone your own bot (Max 5)"),
    BotCommand(command="mybots", description="manage your cloned bots"),
    BotCommand(command="pausebot", description="pause or resume a clone"),
    BotCommand(command="removebot", description="delete a cloned bot"),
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
