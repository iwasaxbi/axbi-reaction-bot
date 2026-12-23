import asyncio
import logging
import random

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import Message, ReactionTypeEmoji

import config
from database import db
from ui_helper import spawn_bg_task

logger = logging.getLogger(__name__)
router = Router(name="reactions")


async def _react_to_message(
    bot: Bot,
    chat_id: int,
    message_id: int,
    delay: float = 0.0,
) -> None:
    if delay > 0:
        await asyncio.sleep(delay)

    # 0ms RAM read — reflects live admin emoji toggles across main bot + all clones
    emojis = db.get_reaction_emojis()
    emoji = random.choice(emojis)

    try:
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=emoji)],
        )
    except TelegramRetryAfter as e:
        await asyncio.sleep(max(1, int(e.retry_after)) + 1)
        try:
            await bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
        except Exception:
            pass
    except (TelegramBadRequest, TelegramForbiddenError):
        # Chat doesn't allow this emoji, reactions disabled, or bot lacks permission
        pass
    except Exception as e:
        logger.debug("set_message_reaction failed (%s/%s): %s", chat_id, message_id, e)


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot) -> None:
    """Auto-react to channel posts with a natural 5–45s random delay."""
    db.track_chat(
        chat_id=message.chat.id,
        chat_type=ChatType.CHANNEL,
        title=message.chat.title or "",
    )
    delay = random.uniform(config.CHANNEL_DELAY_MIN, config.CHANNEL_DELAY_MAX)
    spawn_bg_task(_react_to_message(bot, message.chat.id, message.message_id, delay=delay))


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
