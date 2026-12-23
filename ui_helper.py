import html
import logging
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

import config

logger = logging.getLogger(__name__)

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


def make_btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    """Build an InlineKeyboardButton with optional Bot API style ('primary' | 'danger')."""
    kwargs: dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style:
        kwargs["style"] = style

    try:
        return InlineKeyboardButton(**kwargs)
    except Exception:
        kwargs.pop("style", None)
        return InlineKeyboardButton(**kwargs)


async def safe_edit_media(
    message: Message,
    photo: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> Message | None:
    """Zero-flicker in-place transition using edit_message_media."""
    media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
    try:
        return await message.edit_media(media=media, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return message
        # Fallback if the original message had no media
        try:
            return await message.answer_photo(
                photo=photo,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
        except Exception as send_err:
            logger.debug("Fallback answer_photo failed: %s", send_err)
            return None
    except Exception as e:
        logger.debug("safe_edit_media failed: %s", e)
        return None


# =============================================================================
# CAPTIONS (SMALL CAPS + HTML BLOCKQUOTE)
# =============================================================================


def start_caption(first_name: str, bot_name: str, is_clone: bool = False) -> str:
    tag = "ᴄʟᴏɴᴇ ᴇɴɢɪɴᴇ" if is_clone else "ᴀᴜᴛᴏ-ʀᴇᴀᴄᴛɪᴏɴ ᴇɴɢɪɴᴇ"
    return (
        f"✦ <b>» ʜᴇʏ!!, {esc(first_name)} ✨</b>\n\n"
        f"<blockquote>"
        f"⚡ <b>{esc(sc(bot_name))}</b> — {tag}\n"
        f"• ɪɴꜱᴛᴀɴᴛ ᴀᴜᴛᴏ-ʀᴇᴀᴄᴛɪᴏɴꜱ ɪɴ <b>ᴄʜᴀɴɴᴇʟꜱ</b>, <b>ɢʀᴏᴜᴘꜱ</b> &amp; <b>ᴘᴍꜱ</b>\n"
        f"• ɴᴀᴛᴜʀᴀʟ ʀᴀɴᴅᴏᴍ ᴅᴇʟᴀʏ (5–45ꜱ) ᴏɴ ᴄʜᴀɴɴᴇʟ ᴘᴏꜱᴛꜱ\n"
        f"• ᴄʟᴏɴᴇ ʏᴏᴜʀ ᴏᴡɴ ʙᴏᴛ ɪɴ ꜱᴇᴄᴏɴᴅꜱ ᴡɪᴛʜ /clone"
        f"</blockquote>"
    )


def help_caption() -> str:
    return (
        f"✦ <b>» ʜᴇʟᴘ &amp; ᴄᴏᴍᴍᴀɴᴅꜱ ⚡</b>\n\n"
        f"<blockquote>"
        f"<b>1. ᴀᴜᴛᴏ-ʀᴇᴀᴄᴛɪᴏɴꜱ:</b>\n"
        f"• ᴀᴅᴅ ᴍᴇ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀɴɴᴇʟ ᴏʀ ɢʀᴏᴜᴘ ᴀꜱ ᴀᴅᴍɪɴ.\n"
        f"• ɪ ᴡɪʟʟ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ʀᴇᴀᴄᴛ ᴛᴏ ᴇᴠᴇʀʏ ɴᴇᴡ ᴘᴏꜱᴛ.\n\n"
        f"<b>2. ᴍᴜʟᴛɪ-ʙᴏᴛ ᴄʟᴏɴɪɴɢ:</b>\n"
        f"• <code>/clone &lt;token&gt;</code> — ᴅᴇᴘʟᴏʏ ʏᴏᴜʀ ᴏᴡɴ ʙᴏᴛ\n"
        f"• <code>/mybots</code> — ᴍᴀɴᴀɢᴇ ʏᴏᴜʀ ᴄʟᴏɴᴇᴅ ʙᴏᴛꜱ\n"
        f"• <code>/pausebot</code> — ᴘᴀᴜꜱᴇ / ʀᴇꜱᴜᴍᴇ ᴀ ᴄʟᴏɴᴇ\n"
        f"• <code>/removebot</code> — ꜱᴛᴏᴘ &amp; ᴅᴇʟᴇᴛᴇ ᴀ ᴄʟᴏɴᴇ"
        f"</blockquote>"
    )


def about_caption(bot_name: str) -> str:
    return (
        f"✦ <b>» ᴀʙᴏᴜᴛ {esc(sc(bot_name))} 🕊</b>\n\n"
        f"<blockquote>"
        f"• <b>ꜰʀᴀᴍᴇᴡᴏʀᴋ:</b> ᴀɪᴏɢʀᴀᴍ 3.x (ᴀꜱʏɴᴄ)\n"
        f"• <b>ᴅᴀᴛᴀʙᴀꜱᴇ:</b> ᴍᴏɴɢᴏᴅʙ + ʀᴀᴍ ᴄᴀᴄʜᴇ\n"
        f"• <b>ᴇᴍᴏᴊɪ ᴘᴏᴏʟ:</b> {' '.join(config.DEFAULT_EMOJIS[:8])}\n"
        f"• <b>ꜱᴛᴀᴛᴜꜱ:</b> 24/7 ᴏɴʟɪɴᴇ"
        f"</blockquote>"
    )


def fsub_caption(first_name: str) -> str:
    return (
        f"✦ <b>» ʜᴇʏ!!, ~ {esc(first_name)} 🕊🥀 "
        f"~ʏᴏᴜ ɴᴇᴇᴅ ᴛᴏ ᴊᴏɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟs ᴛᴏ ᴜsᴇ ᴍᴇ... ❗️</b>"
    )


def settings_caption(stats: dict[str, int], photo_counts: dict[str, int]) -> str:
    return (
        f"✦ <b>» ᴀᴅᴍɪɴ ꜱᴇᴛᴛɪɴɢꜱ ᴘᴀɴᴇʟ ⚙️</b>\n\n"
        f"<blockquote>"
        f"• <b>ᴜꜱᴇʀꜱ:</b> <code>{stats.get('users', 0)}</code>\n"
        f"• <b>ᴄʜᴀᴛꜱ:</b> <code>{stats.get('chats', 0)}</code>\n"
        f"• <b>ᴄʟᴏɴᴇꜱ:</b> <code>{stats.get('active_clones', 0)}/{stats.get('total_clones', 0)}</code> ᴀᴄᴛɪᴠᴇ\n"
        f"• <b>ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ:</b> <code>{stats.get('fsub_channels', 0)}</code>\n"
        f"• <b>ᴘʜᴏᴛᴏꜱ:</b> ꜱᴛᴀʀᴛ: <code>{photo_counts.get('START', 0)}</code> | "
        f"ꜰꜱᴜʙ: <code>{photo_counts.get('FSUB', 0)}</code> | "
        f"ꜱᴇᴛᴛɪɴɢꜱ: <code>{photo_counts.get('SETTINGS', 0)}</code>"
        f"</blockquote>"
    )


def photo_pool_caption(photo_counts: dict[str, int]) -> str:
    return (
        f"✦ <b>» ʀᴀɴᴅᴏᴍ ᴘʜᴏᴛᴏꜱ ᴘᴏᴏʟ 🖼</b>\n\n"
        f"<blockquote>"
        f"• <b>START:</b> <code>{photo_counts.get('START', 0)}</code>\n"
        f"• <b>FSUB:</b> <code>{photo_counts.get('FSUB', 0)}</code>\n"
        f"• <b>SETTINGS:</b> <code>{photo_counts.get('SETTINGS', 0)}</code>\n\n"
        f"ꜱᴇʟᴇᴄᴛ ᴀ ᴄᴀᴛᴇɢᴏʀʏ ᴛᴏ ʙᴀᴛᴄʜ-ᴜᴘʟᴏᴀᴅ ᴏʀ ᴄʟᴇᴀʀ."
        f"</blockquote>"
    )


# =============================================================================
# KEYBOARDS (STRICT COLOR & GRID RULES)
# =============================================================================


def start_keyboard(
    bot_username: str,
    is_admin_user: bool = False,
    is_clone: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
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
    ]

    if not is_clone:
        rows.append([
            make_btn("ᴄʟᴏɴᴇ ʙᴏᴛ", callback_data="clone:start", style="primary"),
            make_btn("ᴍʏ ʙᴏᴛꜱ", callback_data="clone:list", style="primary"),
        ])

    rows.append([
        make_btn("ʜᴇʟᴘ", callback_data="nav:help", style="primary"),
        make_btn("ᴀʙᴏᴜᴛ", callback_data="nav:about", style="primary"),
    ])

    if is_admin_user and not is_clone:
        rows.append([
            make_btn("⚙ ꜱᴇᴛᴛɪɴɢꜱ", callback_data="admin:settings", style="danger"),
            make_btn("✕ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ", callback_data="nav:close", style="danger"),
        ])
    else:
        rows.append([
            make_btn("✕ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ", callback_data="nav:close", style="danger"),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_keyboard(target: str = "nav:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("« ʙᴀᴄᴋ", callback_data=target, style="primary"),
                make_btn("✕ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ", callback_data="nav:close", style="danger"),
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
                make_btn("ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟꜱ", callback_data="admin:fsub", style="primary"),
                make_btn("ʀᴀɴᴅᴏᴍ ᴘʜᴏᴛᴏꜱ ᴘᴏᴏʟ", callback_data="admin:photos", style="primary"),
            ],
            [
                make_btn("« ʙᴀᴄᴋ", callback_data="nav:home", style="primary"),
                make_btn("✕ ᴄʟᴏꜱᴇ ᴍᴇɴᴜ", callback_data="nav:close", style="danger"),
            ],
        ]
    )


def photo_pool_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_btn("+ ꜱᴛᴀʀᴛ", callback_data="admin:photo_add:START", style="primary"),
                make_btn("+ ꜰꜱᴜʙ", callback_data="admin:photo_add:FSUB", style="primary"),
                make_btn("+ ꜱᴇᴛᴛɪɴɢꜱ", callback_data="admin:photo_add:SETTINGS", style="primary"),
            ],
            [
                make_btn("ᴄʟᴇᴀʀ ꜱᴛᴀʀᴛ", callback_data="admin:photo_clear:START", style="danger"),
                make_btn("ᴄʟᴇᴀʀ ꜰꜱᴜʙ", callback_data="admin:photo_clear:FSUB", style="danger"),
                make_btn("ᴄʟᴇᴀʀ ꜱᴇᴛᴛɪɴɢꜱ", callback_data="admin:photo_clear:SETTINGS", style="danger"),
            ],
            [
                make_btn("« ʙᴀᴄᴋ", callback_data="admin:settings", style="primary"),
            ],
        ]
    )
