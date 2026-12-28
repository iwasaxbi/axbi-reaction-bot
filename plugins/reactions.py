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
_post_plans: dict[tuple[int, int], list[Optional[str]]] = {}
_cleanup_scheduled: set[tuple[int, int]] = set()

# Per-channel memory of emojis used on the previous post (prevents back-to-back repeats)
_channel_recent_emojis: dict[int, set[str]] = {}

_PRIVATE_LINK_RE = re.compile(r"(?:https?://)?t\.me/c/(\d+)/(\d+)")
_PUBLIC_LINK_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)/(\d+)")


async def _cleanup_post_state(key: tuple[int, int], ttl: int = 960) -> None:
    """Auto-remove per-post slot counter and reaction plan from RAM after 16 minutes."""
    await asyncio.sleep(ttl)
    _wave_slots.pop(key, None)
    _post_plans.pop(key, None)
    _cleanup_scheduled.discard(key)


def _ensure_cleanup(key: tuple[int, int]) -> None:
    """Schedule a single RAM cleanup task per (chat_id, message_id)."""
    if key not in _cleanup_scheduled:
        _cleanup_scheduled.add(key)
        spawn_bg_task(_cleanup_post_state(key))


def _next_wave_delay(chat_id: int, message_id: int) -> float:
    """
    Assign a natural wave slot for (chat_id, message_id):
      - Wave 1 (first 1–2 bots): 2–3 minutes (120–180s)
      - Wave 2 (remaining bots): spread naturally between 7–13 minutes
    """
    key = (chat_id, message_id)
    slot = _wave_slots.get(key, 0) + 1
    _wave_slots[key] = slot
    _ensure_cleanup(key)

    if slot <= config.WAVE1_MAX_BOTS:
        return random.uniform(config.WAVE1_DELAY_MIN, config.WAVE1_DELAY_MAX)
    return random.uniform(max(420, config.WAVE2_DELAY_MIN - 120), config.WAVE2_DELAY_MAX + 60)


def _build_organic_plan(chat_id: int, bot_count: int, allow_skip: bool = False) -> list[Optional[str]]:
    """
    Build a realistic, human-like reaction distribution for one post:
      1. Prioritizes emojis NOT used on the previous post in this channel.
      2. Creates natural clusters (e.g., 🔥x2, ❤️x2, 💯x1, 🤩x1) instead of 1-1-1-1-1-1.
      3. On auto channel posts (allow_skip=True), randomly uses 70%–100% of bots
         so every post doesn't have the exact same total reaction count.
    """
    active_emojis = list(dict.fromkeys(db.get_reaction_emojis()))
    if not active_emojis or bot_count <= 0:
        return []

    if allow_skip and bot_count >= 3:
        min_reactors = max(2, int(round(bot_count * 0.7)))
        target_count = random.randint(min_reactors, bot_count)
    else:
        target_count = bot_count

    # Prioritize fresh emojis that were NOT on the previous post in this channel
    recent = _channel_recent_emojis.get(chat_id, set())
    fresh = [e for e in active_emojis if e not in recent]
    used = [e for e in active_emojis if e in recent]
    random.shuffle(fresh)
    random.shuffle(used)
    ordered_pool = fresh + used

    # Decide how many distinct emojis to use on this post for natural clustering
    pool_size = len(ordered_pool)
    if target_count <= 2 or pool_size == 1:
        distinct_k = min(target_count, pool_size)
    elif target_count == 3:
        distinct_k = min(pool_size, random.choice([2, 3]))
    else:
        min_k = max(2, target_count // 2)
        max_k = min(pool_size, target_count - 1)
        distinct_k = random.randint(min_k, max(min_k, max_k))

    chosen = ordered_pool[:distinct_k]

    # Give every chosen emoji at least 1 reaction, then cluster remaining slots naturally
    counts: dict[str, int] = {e: 1 for e in chosen}
    remaining = target_count - distinct_k
    max_per_emoji = 3 if distinct_k >= 2 else target_count

    while remaining > 0:
        candidates = [e for e in chosen if counts[e] < max_per_emoji]
        if not candidates:
            candidates = chosen
        pick = random.choice(candidates)
        counts[pick] += 1
        remaining -= 1

    plan: list[Optional[str]] = []
    for emoji, cnt in counts.items():
        plan.extend([emoji] * cnt)

    # Pad skipped bots with None so skips are also randomized across bots
    skips = bot_count - target_count
    if skips > 0:
        plan.extend([None] * skips)

    random.shuffle(plan)

    # Remember this post's emojis so the next post in this channel picks fresh ones
    _channel_recent_emojis[chat_id] = set(chosen)
    return plan


def _pop_planned_emoji(chat_id: int, message_id: int, allow_skip: bool = True) -> Optional[str]:
    """Pop the next planned emoji (or None to skip) for an incoming channel post."""
    key = (chat_id, message_id)
    if key not in _post_plans:
        total_bots = 1 + clone_manager.active_count()
        _post_plans[key] = _build_organic_plan(chat_id, total_bots, allow_skip=allow_skip)
        _ensure_cleanup(key)

    plan = _post_plans[key]
    if not plan:
        return None
    return plan.pop()


async def _react_to_message(
    bot: Bot,
    chat_id: int,
    message_id: int,
    delay: float = 0.0,
    emoji: Optional[str] = None,
) -> bool:
    if delay > 0:
        await asyncio.sleep(delay)

    if emoji is None:
        active_emojis = db.get_reaction_emojis()
        emoji = random.choice(active_emojis)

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
# /react COMMAND — INSTANT ORGANIC REACTIONS ON EXISTING / HISTORICAL POSTS
# =============================================================================


@router.message(Command("react"), F.chat.type == ChatType.PRIVATE)
async def cmd_react_old_post(message: Message, bot: Bot) -> None:
    """
    Usage:
      /react <post_link>            -> Instant organic reactions from all bots (0s delay)
      /react <post_link> <end_id>   -> Instant organic reactions on a range (max 30 posts)
      /react <post_link> wave       -> Optional wave delay (2–3m -> 7–13m)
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

    post_ids = list(range(start_id, end_id + 1))
    for mid in post_ids:
        random.shuffle(all_bots)
        plan = _build_organic_plan(chat_id, len(all_bots), allow_skip=False)
        for b, assigned_emoji in zip(all_bots, plan):
            if not assigned_emoji:
                continue
            delay = _next_wave_delay(chat_id, mid) if wave_mode else 0.0
            spawn_bg_task(_react_to_message(b, chat_id, mid, delay=delay, emoji=assigned_emoji))

    mode_text = "ᴡᴀᴠᴇ (2–3ᴍ → 7–13ᴍ)" if wave_mode else "ɪɴꜱᴛᴀɴᴛ (0ꜱ ᴅᴇʟᴀʏ ⚡)"
    await message.answer(
        f"✦ <b>» ʀᴇᴀᴄᴛɪᴏɴꜱ ᴅɪꜱᴘᴀᴛᴄʜᴇᴅ ✅</b>\n\n"
        f"<blockquote>"
        f"❍ <b>ᴄʜᴀɴɴᴇʟ:</b> {esc(chat_title)}\n"
        f"❍ <b>ᴘᴏꜱᴛꜱ:</b> <code>{start_id}</code>"
        f"{f' → <code>{end_id}</code> ({len(post_ids)} ᴘᴏꜱᴛꜱ)' if len(post_ids) > 1 else ''}\n"
        f"❍ <b>ʙᴏᴛꜱ:</b> <code>{len(all_bots)}</code> (ᴍᴀɪɴ + {len(all_bots) - 1} ᴡᴏʀᴋᴇʀꜱ)\n"
        f"❍ <b>ᴍᴏᴅᴇ:</b> {mode_text} • ᴏʀɢᴀɴɪᴄ ᴍɪx"
        f"</blockquote>",
        parse_mode="HTML",
    )


# =============================================================================
# AUTO-REACT HANDLERS (CHANNEL POSTS, GROUPS, PRIVATE CHAT)
# =============================================================================


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot) -> None:
    """Auto-react to channel posts using organic clustering, anti-repeat, and 2-wave timing."""
    db.track_chat(
        chat_id=message.chat.id,
        chat_type=ChatType.CHANNEL,
        title=message.chat.title or "",
    )
    assigned_emoji = _pop_planned_emoji(message.chat.id, message.message_id, allow_skip=True)
    if not assigned_emoji:
        return

    delay = _next_wave_delay(message.chat.id, message.message_id)
    spawn_bg_task(
        _react_to_message(bot, message.chat.id, message.message_id, delay=delay, emoji=assigned_emoji)
    )


@router.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def on_group_message(message: Message, bot: Bot) -> None:
    """Auto-react instantly to group and supergroup messages."""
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
