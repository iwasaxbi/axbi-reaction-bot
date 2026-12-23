import asyncio
import logging

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

import config
from clone_manager import clone_manager
from database import db
from plugins import admin, clone, fsub, reactions, start
from ui_helper import sync_bot_commands

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("axbi-reaction-bot")

MAIN_ALLOWED_UPDATES = ["message", "channel_post", "callback_query"]


# =============================================================================
# RENDER 24/7 KEEP-ALIVE WEB SERVER (aiohttp)
# =============================================================================


async def _health_handler(_request: web.Request) -> web.Response:
    return web.Response(text="OK", status=200)


async def start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=config.PORT)
    await site.start()
    logger.info("Keep-alive HTTP server listening on 0.0.0.0:%d", config.PORT)
    return runner


# =============================================================================
# MAIN ENTRYPOINT
# =============================================================================


async def main() -> None:
    config.validate_config()

    # 1. Start keep-alive server first so Render detects the open port immediately
    web_runner = await start_web_server()

    # 2. Connect to MongoDB & warm RAM cache (0ms photo/reactions/FSub reads)
    await db.connect()
    await db.warm_cache()

    # 3. Initialize Main Bot & Shared Dispatcher (used by main bot + all clones)
    bot = Bot(
        token=config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # Register routers (reactions.router MUST be last so FSM & commands run first)
    dp.include_router(admin.router)
    dp.include_router(fsub.router)
    dp.include_router(clone.router)
    dp.include_router(start.router)
    dp.include_router(reactions.router)

    try:
        me = await bot.get_me()
        logger.info("Main Bot online: @%s (ID: %d)", me.username, me.id)

        # Auto-sync User & Admin Menu commands on startup
        await sync_bot_commands(bot)

        # 4. Bind CloneManager & auto-restore active clones from MongoDB
        clone_manager.setup(main_bot_id=me.id, clone_dp=dp)
        await clone_manager.restore_all_clones()

        # 5. Startup Alive DM to Owner
        if config.OWNER_ID:
            try:
                await bot.send_message(
                    chat_id=config.OWNER_ID,
                    text="<b>›› ʜᴇʏ sᴇɴᴘᴀɪ!!\nɪ'ᴍ ᴀʟɪᴠᴇ ɴᴏᴡ 🍃...</b>",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.warning("Startup alive DM failed: %s", e)

        # 6. Start Main Bot polling
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=MAIN_ALLOWED_UPDATES)
    finally:
        logger.info("Shutting down...")
        await clone_manager.shutdown_all()
        await bot.session.close()
        await db.close()
        await web_runner.cleanup()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
