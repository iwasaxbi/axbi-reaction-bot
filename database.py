import asyncio
import logging
import random
import time
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

import config

logger = logging.getLogger(__name__)

# Full standard Telegram reaction emojis available in the in-bot picker
ALL_AVAILABLE_EMOJIS: list[str] = [
    "❤️", "👍", "👎", "🔥", "🥰", "👏", "😁", "🤔", "🤯", "😱",
    "🎉", "🤩", "🙏", "👌", "🕊", "🥴", "😍", "🐳", "❤️‍🔥", "🌚",
    "🌭", "💯", "🏆", "💔", "🍓", "🍾", "💋", "😈", "😴", "😭",
    "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈", "😇", "😨", "🤝", "✍️",
    "🤗", "🫡", "🎅", "⚡", "🎄", "☃️", "💅", "🤪", "🗿", "🆒",
    "💘", "🙉", "🦄", "😘", "💊", "🙊", "😎", "👾", "🤷‍♂️", "🤷",
    "🤷‍♀️",
]

# 1-Tap Reaction Templates (Presets)
REACTION_TEMPLATES: dict[str, dict[str, Any]] = {
    "dark": {
        "label": "ᴅᴀʀᴋ / ᴀᴇꜱᴛʜᴇᴛɪᴄ",
        "emojis": ["🔥", "🤩", "🐳", "❤️‍🔥", "⚡", "😈", "🗿", "👀"],
    },
    "clean": {
        "label": "ᴄʟᴇᴀɴ / ᴘᴏꜱɪᴛɪᴠᴇ",
        "emojis": ["❤️", "🔥", "👍", "🥰", "👏", "🎉", "🤩", "💯"],
    },
    "hype": {
        "label": "ʜʏᴘᴇ / ᴀɴɪᴍᴇ",
        "emojis": ["🔥", "⚡", "🤯", "🤩", "💯", "😈", "👀", "👾"],
    },
}


class Database:
    def __init__(self) -> None:
        self.client: AsyncIOMotorClient | None = None
        self.db = None

        # Collections
        self.users = None
        self.clones = None
        self.fsub_channels = None
        self.photos = None
        self.chats = None
        self.settings = None

        # In-Memory RAM Caches (0ms reads)
        self._photo_pool: list[str] = []
        self._photo_bag: list[str] = []
        self._last_photo: str | None = None

        self._reaction_emojis: list[str] = list(config.DEFAULT_EMOJIS)
        self._fsub_cache: list[dict[str, Any]] = []
        self._known_users: set[int] = set()
        self._known_chats: set[int] = set()

        # Strong references for fire-and-forget background tasks
        self._bg_tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:
        """Run a non-blocking DB write safely without GC-dropping the task."""
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def connect(self) -> None:
        self.client = AsyncIOMotorClient(
            config.MONGO_URI,
            serverSelectionTimeoutMS=10000,
            maxPoolSize=20,
        )
        self.db = self.client[config.DB_NAME]
        self.users = self.db["users"]
        self.clones = self.db["clones"]
        self.fsub_channels = self.db["fsub_channels"]
        self.photos = self.db["photos"]
        self.chats = self.db["chats"]
        self.settings = self.db["settings"]

        await self.client.admin.command("ping")
        logger.info("Connected to MongoDB (%s).", config.DB_NAME)

    async def warm_cache(self) -> None:
        """Load global photo pool, reaction emojis, FSub channels, and known IDs into RAM."""
        try:
            # 1. Global Photo Pool (auto-merges any legacy START/FSUB/SETTINGS docs)
            merged_photos: list[str] = []
            seen: set[str] = set()
            async for doc in self.photos.find({}):
                for fid in doc.get("file_ids", []):
                    if fid and fid not in seen:
                        seen.add(fid)
                        merged_photos.append(fid)

            self._photo_pool = merged_photos
            self._photo_bag = []
            self._last_photo = None

            # 2. Reaction Emojis
            react_doc = await self.settings.find_one({"_id": "reactions"})
            if react_doc and react_doc.get("emojis"):
                self._reaction_emojis = list(react_doc["emojis"])
            else:
                self._reaction_emojis = list(config.DEFAULT_EMOJIS)

            # 3. FSub Channels
            self._fsub_cache = []
            async for doc in self.fsub_channels.find({}).sort("added_at", 1):
                self._fsub_cache.append({
                    "channel_id": doc["_id"],
                    "title": doc.get("title", "Channel"),
                    "invite_link": doc.get("invite_link", ""),
                })

            # 4. Known Users & Chats
            self._known_users = {
                doc["_id"] async for doc in self.users.find({}, {"_id": 1})
            }
            self._known_chats = {
                doc["_id"] async for doc in self.chats.find({}, {"_id": 1})
            }

            logger.info(
                "RAM Cache warmed | Global Photos: %d | Reactions: %d | FSub: %d | Users: %d | Chats: %d",
                len(self._photo_pool),
                len(self._reaction_emojis),
                len(self._fsub_cache),
                len(self._known_users),
                len(self._known_chats),
            )
        except Exception as e:
            logger.error("Failed to warm RAM cache: %s", e)

    async def close(self) -> None:
        if self.client:
            self.client.close()

    # =========================================================================
    # GLOBAL RANDOM PHOTOS POOL (SHUFFLE-BAG: ZERO REPEATS UNTIL FULL CYCLE)
    # =========================================================================

    def _refill_photo_bag(self) -> None:
        bag = list(self._photo_pool)
        random.shuffle(bag)
        # Prevent back-to-back repeat across cycle boundaries
        if len(bag) > 1 and bag[-1] == self._last_photo:
            bag[0], bag[-1] = bag[-1], bag[0]
        self._photo_bag = bag

    def get_random_photo(self, category: str = "GLOBAL") -> str:
        """Pick the next unique photo from the global shuffle-bag (0ms RAM read)."""
        if not self._photo_pool:
            return config.FALLBACK_PHOTO
        if len(self._photo_pool) == 1:
            self._last_photo = self._photo_pool[0]
            return self._photo_pool[0]

        if not self._photo_bag:
            self._refill_photo_bag()

        choice = self._photo_bag.pop()
        self._last_photo = choice
        return choice

    def get_photo_count(self) -> int:
        return len(self._photo_pool)

    async def add_photos_to_pool(self, file_ids: list[str]) -> int:
        if not file_ids:
            return 0
        existing = set(self._photo_pool)
        new_ids = [fid for fid in file_ids if fid and fid not in existing]
        if not new_ids:
            return 0

        self._photo_pool.extend(new_ids)
        # Add new photos into the active bag and reshuffle so they appear right away
        self._photo_bag.extend(new_ids)
        random.shuffle(self._photo_bag)

        await self.photos.update_one(
            {"_id": "GLOBAL"},
            {"$addToSet": {"file_ids": {"$each": new_ids}}},
            upsert=True,
        )
        return len(new_ids)

    async def clear_photo_pool(self) -> None:
        self._photo_pool = []
        self._photo_bag = []
        self._last_photo = None
        await self.photos.delete_many({})

    # =========================================================================
    # DYNAMIC REACTION EMOJIS (RAM-CACHED + MONGODB PERSISTED)
    # =========================================================================

    def get_reaction_emojis(self) -> list[str]:
        return list(self._reaction_emojis) if self._reaction_emojis else list(config.DEFAULT_EMOJIS)

    async def toggle_reaction_emoji(self, emoji: str) -> tuple[bool, list[str]]:
        """Toggle an emoji ON/OFF. Returns (changed, updated_list)."""
        if emoji in self._reaction_emojis:
            # Always keep at least 1 emoji active
            if len(self._reaction_emojis) <= 1:
                return False, list(self._reaction_emojis)
            self._reaction_emojis.remove(emoji)
        else:
            self._reaction_emojis.append(emoji)

        await self.settings.update_one(
            {"_id": "reactions"},
            {"$set": {"emojis": self._reaction_emojis}},
            upsert=True,
        )
        return True, list(self._reaction_emojis)

    async def set_reaction_emojis(self, emojis: list[str]) -> list[str]:
        """Replace active reaction emojis with a template or custom list."""
        cleaned = [e for e in emojis if e in ALL_AVAILABLE_EMOJIS]
        if not cleaned:
            cleaned = list(config.DEFAULT_EMOJIS)
        self._reaction_emojis = cleaned
        await self.settings.update_one(
            {"_id": "reactions"},
            {"$set": {"emojis": self._reaction_emojis}},
            upsert=True,
        )
        return list(self._reaction_emojis)

    async def reset_reaction_emojis(self) -> list[str]:
        return await self.set_reaction_emojis(list(config.DEFAULT_EMOJIS))

    # =========================================================================
    # USERS & CHATS (NON-BLOCKING BACKGROUND WRITES)
    # =========================================================================

    def ensure_user(self, user_id: int, first_name: str = "", username: str = "") -> None:
        if user_id in self._known_users:
            return
        self._known_users.add(user_id)
        self._spawn(self._save_user(user_id, first_name, username))

    async def _save_user(self, user_id: int, first_name: str, username: str) -> None:
        try:
            await self.users.update_one(
                {"_id": user_id},
                {
                    "$set": {
                        "first_name": first_name or "",
                        "username": username or "",
                    },
                    "$setOnInsert": {"joined_at": int(time.time())},
                },
                upsert=True,
            )
        except Exception as e:
            logger.debug("User upsert failed (%s): %s", user_id, e)

    def track_chat(self, chat_id: int, chat_type: str, title: str = "") -> None:
        if chat_id in self._known_chats:
            return
        self._known_chats.add(chat_id)
        self._spawn(self._save_chat(chat_id, chat_type, title))

    async def _save_chat(self, chat_id: int, chat_type: str, title: str) -> None:
        try:
            await self.chats.update_one(
                {"_id": chat_id},
                {
                    "$set": {"chat_type": chat_type, "title": title or ""},
                    "$setOnInsert": {"added_at": int(time.time())},
                },
                upsert=True,
            )
        except Exception as e:
            logger.debug("Chat upsert failed (%s): %s", chat_id, e)

    async def get_all_user_ids(self) -> list[int]:
        if self._known_users:
            return list(self._known_users)
        return [doc["_id"] async for doc in self.users.find({}, {"_id": 1})]

    async def remove_user(self, user_id: int) -> None:
        self._known_users.discard(user_id)
        try:
            await self.users.delete_one({"_id": user_id})
        except Exception:
            pass

    # =========================================================================
    # FORCE SUBSCRIBE (FSUB) CHANNELS (RAM-CACHED)
    # =========================================================================

    def get_fsub_channels(self) -> list[dict[str, Any]]:
        return list(self._fsub_cache)

    async def add_fsub_channel(self, channel_id: int, title: str, invite_link: str) -> None:
        now = int(time.time())
        await self.fsub_channels.update_one(
            {"_id": channel_id},
            {
                "$set": {"title": title, "invite_link": invite_link},
                "$setOnInsert": {"added_at": now},
            },
            upsert=True,
        )
        self._fsub_cache = [c for c in self._fsub_cache if c["channel_id"] != channel_id]
        self._fsub_cache.append({
            "channel_id": channel_id,
            "title": title,
            "invite_link": invite_link,
        })

    async def remove_fsub_channel(self, channel_id: int) -> bool:
        res = await self.fsub_channels.delete_one({"_id": channel_id})
        self._fsub_cache = [c for c in self._fsub_cache if c["channel_id"] != channel_id]
        return res.deleted_count > 0

    # =========================================================================
    # MULTI-BOT CLONES
    # =========================================================================

    async def save_clone(
        self,
        bot_id: int,
        token: str,
        username: str,
        first_name: str,
        owner_id: int,
    ) -> None:
        await self.clones.update_one(
            {"_id": bot_id},
            {
                "$set": {
                    "token": token,
                    "username": username,
                    "first_name": first_name,
                    "owner_id": owner_id,
                    "paused": False,
                },
                "$setOnInsert": {"created_at": int(time.time())},
            },
            upsert=True,
        )

    async def get_all_clones(self) -> list[dict[str, Any]]:
        return [doc async for doc in self.clones.find({}).sort("created_at", 1)]

    async def get_user_clones(self, owner_id: int) -> list[dict[str, Any]]:
        return [
            doc async for doc in self.clones.find({"owner_id": owner_id}).sort("created_at", 1)
        ]

    async def get_clone_by_id(self, bot_id: int) -> dict[str, Any] | None:
        return await self.clones.find_one({"_id": bot_id})

    async def count_user_clones(self, owner_id: int) -> int:
        return await self.clones.count_documents({"owner_id": owner_id})

    async def set_clone_paused(self, bot_id: int, paused: bool) -> None:
        await self.clones.update_one({"_id": bot_id}, {"$set": {"paused": paused}})

    async def delete_clone(self, bot_id: int) -> bool:
        res = await self.clones.delete_one({"_id": bot_id})
        return res.deleted_count > 0

    # =========================================================================
    # STATS
    # =========================================================================

    async def get_stats(self) -> dict[str, int]:
        total_users = len(self._known_users)
        total_chats = len(self._known_chats)
        total_clones = await self.clones.count_documents({})
        active_clones = await self.clones.count_documents({"paused": False})
        return {
            "users": total_users,
            "chats": total_chats,
            "total_clones": total_clones,
            "active_clones": active_clones,
            "fsub_channels": len(self._fsub_cache),
        }


db = Database()
