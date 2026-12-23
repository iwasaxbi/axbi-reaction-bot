import asyncio
import logging
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramConflictError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)

import config
from database import db

logger = logging.getLogger(__name__)

# Only fetch updates clones actually need (keeps RAM & bandwidth minimal)
CLONE_ALLOWED_UPDATES = ["message", "channel_post", "callback_query"]


class CloneManager:
    def __init__(self) -> None:
        self.main_bot_id: int = 0
        self._clone_dp: Dispatcher | None = None
        self._bots: dict[int, Bot] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._bg_tasks: set[asyncio.Task] = set()

    def setup(self, main_bot_id: int, clone_dp: Dispatcher) -> None:
        """Bind main bot ID and the shared lightweight Dispatcher for all clones."""
        self.main_bot_id = main_bot_id
        self._clone_dp = clone_dp

    def is_clone(self, bot_id: int) -> bool:
        return self.main_bot_id != 0 and bot_id != self.main_bot_id

    def is_running(self, bot_id: int) -> bool:
        task = self._tasks.get(bot_id)
        return task is not None and not task.done()

    def active_count(self) -> int:
        return sum(1 for t in self._tasks.values() if not t.done())

    # =========================================================================
    # TOKEN VALIDATION & LIFECYCLE
    # =========================================================================

    async def validate_token(self, token: str) -> tuple[bool, dict[str, Any] | str]:
        """Verify a @BotFather token and return basic bot metadata."""
        token = token.strip()
        if ":" not in token or len(token) < 30:
            return False, "ɪɴᴠᴀʟɪᴅ ʙᴏᴛ ᴛᴏᴋᴇɴ ꜰᴏʀᴍᴀᴛ."

        if token == config.BOT_TOKEN:
            return False, "ʏᴏᴜ ᴄᴀɴɴᴏᴛ ᴄʟᴏɴᴇ ᴛʜᴇ ᴍᴀɪɴ ʙᴏᴛ ᴛᴏᴋᴇɴ."

        test_bot = Bot(
            token=token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            me = await test_bot.get_me()
            return True, {
                "bot_id": me.id,
                "username": me.username or "",
                "first_name": me.first_name or "Clone Bot",
            }
        except TelegramUnauthorizedError:
            return False, "ɪɴᴠᴀʟɪᴅ ᴏʀ ʀᴇᴠᴏᴋᴇᴅ ʙᴏᴛ ᴛᴏᴋᴇɴ."
        except Exception as e:
            logger.debug("Token validation error: %s", e)
            return False, "ᴄᴏᴜʟᴅ ɴᴏᴛ ᴠᴇʀɪꜰʏ ᴛᴏᴋᴇɴ. ᴘʟᴇᴀꜱᴇ ᴛʀʏ ᴀɢᴀɪɴ."
        finally:
            await test_bot.session.close()

    async def add_and_start_clone(
        self,
        token: str,
        owner_id: int,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Validate, check quota, save to MongoDB, and launch polling."""
        if not config.is_admin(owner_id):
            current = await db.count_user_clones(owner_id)
            if current >= config.MAX_USER_CLONES:
                return (
                    False,
                    f"ᴄʟᴏɴᴇ ʟɪᴍɪᴛ ʀᴇᴀᴄʜᴇᴅ ({config.MAX_USER_CLONES}/{config.MAX_USER_CLONES}). ʀᴇᴍᴏᴠᴇ ᴀ ʙᴏᴛ ꜰɪʀꜱᴛ.",
                    None,
                )

        ok, info = await self.validate_token(token)
        if not ok or not isinstance(info, dict):
            return False, str(info), None

        bot_id = info["bot_id"]
        existing = await db.get_clone_by_id(bot_id)
        if existing and existing.get("owner_id") != owner_id and not config.is_admin(owner_id):
            return False, "ᴛʜɪꜱ ʙᴏᴛ ɪꜱ ᴀʟʀᴇᴀᴅʏ ᴄʟᴏɴᴇᴅ ʙʏ ᴀɴᴏᴛʜᴇʀ ᴜꜱᴇʀ.", None

        await db.save_clone(
            bot_id=bot_id,
            token=token.strip(),
            username=info["username"],
            first_name=info["first_name"],
            owner_id=owner_id,
        )

        started = await self.start_clone(bot_id=bot_id, token=token.strip(), username=info["username"])
        if not started:
            return False, "ꜱᴀᴠᴇᴅ ᴛᴏ ᴅʙ, ʙᴜᴛ ꜰᴀɪʟᴇᴅ ᴛᴏ ꜱᴛᴀʀᴛ ᴘᴏʟʟɪɴɢ.", None

        return True, "ᴄʟᴏɴᴇ ᴅᴇᴘʟᴏʏᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ.", info

    async def start_clone(self, bot_id: int, token: str, username: str = "") -> bool:
        """Start a lightweight polling loop for a single cloned bot."""
        if self._clone_dp is None:
            logger.error("CloneManager.setup() must be called before starting clones.")
            return False

        # Clean up any previous instance of this bot_id first
        if bot_id in self._tasks:
            await self.stop_clone(bot_id)

        bot = Bot(
            token=token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            await bot.delete_webhook(drop_pending_updates=True)
        except TelegramUnauthorizedError:
            await bot.session.close()
            logger.warning("Clone %s (@%s) token revoked; skipping start.", bot_id, username)
            return False
        except Exception as e:
            logger.debug("delete_webhook warning for clone %s: %s", bot_id, e)

        self._bots[bot_id] = bot
        task = asyncio.create_task(
            self._poll_loop(bot_id, bot, username),
            name=f"clone_poll_{bot_id}",
        )
        self._tasks[bot_id] = task
        logger.info("Started clone bot: %s (@%s)", bot_id, username or "unknown")
        return True

    async def stop_clone(self, bot_id: int) -> None:
        """Stop polling and close the HTTP session for a cloned bot."""
        task = self._tasks.pop(bot_id, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        bot = self._bots.pop(bot_id, None)
        if bot:
            try:
                await bot.session.close()
            except Exception:
                pass
        logger.info("Stopped clone bot: %s", bot_id)

    async def pause_clone(self, bot_id: int) -> None:
        await db.set_clone_paused(bot_id, True)
        await self.stop_clone(bot_id)

    async def resume_clone(self, bot_id: int) -> bool:
        doc = await db.get_clone_by_id(bot_id)
        if not doc:
            return False
        await db.set_clone_paused(bot_id, False)
        return await self.start_clone(
            bot_id=bot_id,
            token=doc["token"],
            username=doc.get("username", ""),
        )

    async def remove_clone(self, bot_id: int) -> bool:
        await self.stop_clone(bot_id)
        return await db.delete_clone(bot_id)

    async def restore_all_clones(self) -> int:
        """Auto-restore all non-paused clones from MongoDB on startup."""
        clones = await db.get_all_clones()
        restored = 0
        for doc in clones:
            if doc.get("paused"):
                continue
            ok = await self.start_clone(
                bot_id=doc["_id"],
                token=doc["token"],
                username=doc.get("username", ""),
            )
            if ok:
                restored += 1
        logger.info("Restored %d/%d cloned bots from MongoDB.", restored, len(clones))
        return restored

    async def shutdown_all(self) -> None:
        """Gracefully stop all running clones on process exit."""
        bot_ids = list(self._tasks.keys())
        if bot_ids:
            await asyncio.gather(*(self.stop_clone(bid) for bid in bot_ids), return_exceptions=True)

    # =========================================================================
    # LIGHTWEIGHT POLLING LOOP (SHARED DISPATCHER)
    # =========================================================================

    def _dispatch_update(self, bot: Bot, update) -> None:
        task = asyncio.create_task(self._safe_feed(bot, update))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _safe_feed(self, bot: Bot, update) -> None:
        try:
            if self._clone_dp is not None:
                await self._clone_dp.feed_update(bot, update)
        except Exception as e:
            logger.debug("Clone update dispatch error (%s): %s", bot.id, e)

    async def _poll_loop(self, bot_id: int, bot: Bot, username: str) -> None:
        offset: int | None = None
        backoff = 1.0

        while True:
            try:
                updates = await bot.get_updates(
                    offset=offset,
                    timeout=30,
                    allowed_updates=CLONE_ALLOWED_UPDATES,
                )
                backoff = 1.0
                for update in updates:
                    offset = update.update_id + 1
                    self._dispatch_update(bot, update)

            except asyncio.CancelledError:
                break

            except TelegramUnauthorizedError:
                logger.warning("Clone %s (@%s) unauthorized (revoked). Pausing.", bot_id, username)
                await db.set_clone_paused(bot_id, True)
                break

            except TelegramConflictError:
                logger.warning("Clone %s (@%s) conflict (running elsewhere). Retrying in 15s.", bot_id, username)
                await asyncio.sleep(15)

            except TelegramRetryAfter as e:
                await asyncio.sleep(max(1, int(e.retry_after)) + 1)

            except TelegramNetworkError:
                await asyncio.sleep(min(backoff, 15.0))
                backoff = min(backoff * 2, 15.0)

            except Exception as e:
                logger.debug("Clone %s polling error: %s", bot_id, e)
                await asyncio.sleep(min(backoff, 15.0))
                backoff = min(backoff * 2, 15.0)

        # Clean up references if loop exited on its own
        self._tasks.pop(bot_id, None)
        self._bots.pop(bot_id, None)
        try:
            await bot.session.close()
        except Exception:
            pass


clone_manager = CloneManager()
