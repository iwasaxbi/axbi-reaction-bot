import asyncio
import logging
import random
import re
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command
from aiogram.types import Message, ReactionTypeEmoji

import config
from clone_manager import clone_manager
from database import db
from ui_helper import esc, spawn_bg_task

logger = logging.getLogger(__name__)
router = Router(name="reactions")

# In-memory per-post trackers: keyed by (chat_id, message_id)
_wave_slots: dict[tuple[int, int], int] = {}
_emoji_bags: dict[tuple[int, int], list[str]] = {}
_cleanup_scheduled: set[tuple[int, int]] = set()

_PRIVATE_LINK_RE = re.compile(r"(?:https?://)?t\.me/c/(\d+)/(\d+)")
_PUBLIC_LINK_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)/(\d+)")


async def _cleanup_post_state(key: tuple[int, int], ttl: int = 900) -> None:
    """Auto-remove post slot counter and emoji bag from RAM after 15 minutes."""
    await asyncio.sleep(ttl)
    _wave_slots.pop(key, None)
    _emoji_bags.pop(key, None)
    _cleanup_scheduled.discard(key)


def _ensure_cleanup(key: tuple[int, int]) -> None:
    """Schedule a single RAM cleanup task per (chat_id, message_id)."""
    if key not in _cleanup_scheduled:
        _cleanup_scheduled.add(key)
        spawn_bg_task(_cleanup_post_state(key))


def _next_wave_delay(chat_id: int, message_id: int) -> float:
    """
    Assign a wave slot for (chat_id, message_id):
      - Wave 1 (first 1–2 bots): 2–3 minutes (120–180s)
      - Wave 2 (remaining bots): ~9–12 minutes (540–720s)
    """
    key = (chat_id, message_id)
    slot = _wave_slots.get(key, 0) + 1
    _wave_slots[key] = slot
    _ensure_cleanup(key)

    if slot <= config.WAVE1_MAX_BOTS:
        return random.uniform(config.WAVE1_DELAY_MIN, config.WAVE1_DELAY_MAX)
    return random.uniform(config.WAVE2_DELAY_MIN, config.WAVE2_DELAY_MAX)


def _next_unique_emoji(chat_id: int, message_id: int) -> str:
    """
    Pop a unique reaction emoji for (chat_id, message_id) from a per-post shuffle-bag.
    Guarantees zero duplicate reactions per post until all active emojis are used.
    Also respects live admin emoji ON/OFF toggles during wave delays.
    """
    # 0ms RAM read — deduplicated defensively
    active_emojis = list(dict.fromkeys(db.get_reaction_emojis()))
    active_set = set(active_emojis)

    key = (chat_id, message_id)
    bag = _emoji_bags.get(key)
    if bag:
        # Remove any emoji the admin turned OFF since the bag was created
        bag = [e for e in bag if e in active_set]

    if not bag:
        bag = list(active_emojis)
        random.shuffle(bag)

    emoji = bag.pop()
    _emoji_bags[key] = bag
    _ensure_cleanup(key)
    return emoji


async def _react_to_message(
    bot: Bot,
    chat_id: int,
    message_id: int,
    delay: float = 0.0,
) -> bool:
    if delay > 0:
        await asyncio.sleep(delay)

    emoji = _next_unique_emoji(chat_id, message_id)

    try:
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=emoji)],
        )
        return True
    except TelegramRetryAfter as e:
        await asyncio.sleep(max(1, int(e.retry_after)) + 1)
        try:
            await bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
            return True
        except Exception:
            return False
    except (TelegramBadRequest, TelegramForbiddenError):
        return False
    except Exception as e:
        logger.debug("set_message_reaction failed (%s/%s): %s", chat_id, message_id, e)
        return False


def _parse_post_link(link: str) -> tuple[Optional[int | str], Optional[int]]:
    """Parse a public or private Telegram post link into (chat_ref, message_id)."""
    m = _PRIVATE_LINK_RE.search(link)
    if m:
        return int(f"-100{m.group(1)}"), int(m.group(2))

    m = _PUBLIC_LINK_RE.search(link)
    if m:
        return f"@{m.group(1)}", int(m.group(2))

    return None, None


# =============================================================================
# /react COMMAND — INSTANT REACTIONS ON EXISTING / HISTORICAL CHANNEL POSTS
# =============================================================================


@router.message(Command("react"), F.chat.type == ChatType.PRIVATE)
async def cmd_react_old_post(message: Message, bot: Bot) -> None:
    """
    Usage:
      /react <post_link>            -> Instant unique reactions from all bots (0s delay)
      /react <post_link> <end_id>   -> Instant unique reactions on a range (max 30 posts)
      /react <post_link> wave       -> Optional wave delay (2–3m -> 9–12m)
    """
    if not message.from_user or clone_manager.is_clone(bot.id):
        return
    if not config.is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    # Guard against accidental double command like "/react /react <link>"
    while len(parts) > 1 and parts[1].lower().startswith("/react"):
        parts.pop(1)

    if len(parts) < 2:
        await message.answer(
            "✦ <b>» ʀᴇᴀᴄᴛ ᴛᴏ ᴇxɪꜱᴛɪɴɢ ᴘᴏꜱᴛꜱ ⚡</b>\n\n"
            "<blockquote>"
            "<b>ꜱɪɴɢʟᴇ ᴘᴏꜱᴛ (ɪɴꜱᴛᴀɴᴛ — 0ꜱ ᴅᴇʟᴀʏ):</b>\n"
            "<code>/react https://t.me/channel/125</code>\n\n"
            "<b>ᴍᴜʟᴛɪᴘʟᴇ ᴘᴏꜱᴛꜱ (ʀᴀɴɢᴇ, ᴍᴀx 30):</b>\n"
            "<code>/react https://t.me/channel/110 125</code>\n\n"
            "<b>ᴏᴘᴛɪᴏɴᴀʟ ᴡᴀᴠᴇ ᴍᴏᴅᴇ:</b>\n"
            "<code>/react https://t.me/channel/125 wave</code>"
            "</blockquote>",
            parse_mode="HTML",
        )
        return

    chat_ref, start_id = _parse_post_link(parts[1])
    if chat_ref is None or start_id is None:
        await message.answer(
            "✦ <b>» ɪɴᴠᴀʟɪᴅ ᴘᴏꜱᴛ ʟɪɴᴋ ❗️</b>\n\n"
            "<blockquote>ᴜꜱᴇ ᴀ ᴠᴀʟɪᴅ <code>t.me/channel/123</code> ᴏʀ <code>t.me/c/.../123</code> ʟɪɴᴋ.</blockquote>",
            parse_mode="HTML",
        )
        return

    wave_mode = False
    end_id = start_id

    if len(parts) >= 3:
        arg2 = parts[2].strip().lower()
        if arg2 == "wave":
            wave_mode = True
        elif arg2.isdigit():
            end_id = int(arg2)
            if end_id < start_id:
                start_id, end_id = end_id, start_id
            if (end_id - start_id + 1) > 30:
                await message.answer(
                    "✦ <b>» ʀᴀɴɢᴇ ᴛᴏᴏ ʟᴀʀɢᴇ ❗️</b>\n\n"
                    "<blockquote>ᴍᴀxɪᴍᴜᴍ <b>30 ᴘᴏꜱᴛꜱ</b> ᴀᴛ ᴀ ᴛɪᴍᴇ ᴛᴏ ᴀᴠᴏɪᴅ ꜰʟᴏᴏᴅᴡᴀɪᴛ.</blockquote>",
                    parse_mode="HTML",
                )
                return

    if len(parts) >= 4 and parts[3].strip().lower() == "wave":
        wave_mode = True

    # Resolve public @username to numeric chat_id
    try:
        chat = await bot.get_chat(chat_ref)
        chat_id = chat.id
        chat_title = chat.title or str(chat_id)
    except Exception as e:
        await message.answer(
            f"✦ <b>» ᴄᴀɴɴᴏᴛ ᴀᴄᴄᴇꜱꜱ ᴄʜᴀɴɴᴇʟ ❗️</b>\n\n"
            f"<blockquote>ᴍᴀᴋᴇ ꜱᴜʀᴇ ᴛʜᴇ ᴍᴀɪɴ ʙᴏᴛ ɪꜱ ᴀɴ ᴀᴅᴍɪɴ ᴛʜᴇʀᴇ.\n<code>{esc(e)}</code></blockquote>",
            parse_mode="HTML",
        )
        return

    # Collect Main Bot + all currently running Worker Clones
    all_bots: list[Bot] = [bot, *clone_manager._bots.values()]
    random.shuffle(all_bots)

    post_ids = list(range(start_id, end_id + 1))
    for mid in post_ids:
        for b in all_bots:
            delay = _next_wave_delay(chat_id, mid) if wave_mode else 0.0
            spawn_bg_task(_react_to_message(b, chat_id, mid, delay=delay))

    mode_text = "ᴡᴀᴠᴇ (2–3ᴍ → 9–12ᴍ)" if wave_mode else "ɪɴꜱᴛᴀɴᴛ (0ꜱ ᴅᴇʟᴀʏ ⚡)"
    await message.answer(
        f"✦ <b>» ʀᴇᴀᴄᴛɪᴏɴꜱ ᴅɪꜱᴘᴀᴛᴄʜᴇᴅ ✅</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴄʜᴀɴɴᴇʟ:</b> {esc(chat_title)}\n"
        f"❍ <b>ᴘᴏꜱᴛꜱ:</b> <code>{start_id}</code>"
        f"{f' → <code>{end_id}</code> ({len(post_ids)} ᴘᴏꜱᴛꜱ)' if len(post_ids) > 1 else ''}\n"
        f"❍ <b>ʙᴏᴛꜱ:</b> <code>{len(all_bots)}</code> (ᴍᴀɪɴ + {len(all_bots) - 1} ᴡᴏʀᴋᴇʀꜱ)\n"
        f"❍ <b>ᴍᴏᴅᴇ:</b> {mode_text}"
        f"</blockquote>",
        parse_mode="HTML",
    )


# =============================================================================
# AUTO-REACT HANDLERS (CHANNEL POSTS, GROUPS, PRIVATE CHAT)
# =============================================================================


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot) -> None:
    """Auto-react to channel posts using coordinated 2-wave timing and unique emojis."""
    db.track_chat(
        chat_id=message.chat.id,
        chat_type=ChatType.CHANNEL,
        title=message.chat.title or "",
    )
    delay = _next_wave_delay(message.chat.id, message.message_id)
    spawn_bg_task(_react_to_message(bot, message.chat.id, message.message_id, delay=delay))


@router.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def on_group_message(message: Message, bot: Bot) -> None:
    """Auto-react instantly to group and supergroup messages with unique emojis."""
    if message.new_chat_members or message.left_chat_member or message.pinned_message:
        return

    db.track_chat(
        chat_id=message.chat.id,
        chat_type=str(message.chat.type),
        title=message.chat.title or "",
    )
    spawn_bg_task(_react_to_message(bot, message.chat.id, message.message_id, delay=0.0))


@router.message(F.chat.type == ChatType.PRIVATE)
async def on_private_message(message: Message, bot: Bot) -> None:
    """Auto-react to normal private chat messages (skipping slash commands)."""
    if message.text and message.text.startswith("/"):
        return
    spawn_bg_task(_react_to_message(bot, message.chat.id, message.message_id, delay=0.0))
