import asyncio
import logging
import random
import time
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

import config

logger = logging.getLogger(__name__)

VALID_PHOTO_CATEGORIES = ("START", "FSUB", "SETTINGS")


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

        # In-Memory RAM Caches (0ms reads)
        self._photo_cache: dict[str, list[str]] = {c: [] for c in VALID_PHOTO_CATEGORIES}
        self._last_photo: dict[str, str] = {}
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

        await self.client.admin.command("ping")
        logger.info("Connected to MongoDB (%s).", config.DB_NAME)

    async def warm_cache(self) -> None:
        """Load photo pools, FSub channels, and known IDs into RAM on startup."""
        try:
            # 1. Photo Pools
            self._photo_cache = {c: [] for c in VALID_PHOTO_CATEGORIES}
            async for doc in self.photos.find({}):
                cat = doc.get("_id")
                if cat in self._photo_cache:
                    self._photo_cache[cat] = list(doc.get("file_ids", []))

            # 2. FSub Channels
            self._fsub_cache = []
            async for doc in self.fsub_channels.find({}).sort("added_at", 1):
                self._fsub_cache.append({
                    "channel_id": doc["_id"],
                    "title": doc.get("title", "Channel"),
                    "invite_link": doc.get("invite_link", ""),
                })

            # 3. Known Users & Chats (avoids redundant writes on every update)
            self._known_users = {
                doc["_id"] async for doc in self.users.find({}, {"_id": 1})
            }
            self._known_chats = {
                doc["_id"] async for doc in self.chats.find({}, {"_id": 1})
            }

            logger.info(
                "RAM Cache warmed | Photos: %s | FSub: %d | Users: %d | Chats: %d",
                self.get_photo_counts(),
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
    # RANDOM PHOTOS POOL (RAM-FIRST, 0ms LATENCY, NO BACK-TO-BACK REPEATS)
    # =========================================================================

    def get_random_photo(self, category: str) -> str:
        """Pick a random file_id from RAM without repeating the previous one."""
        cat = category.upper()
        pool = self._photo_cache.get(cat, [])
        if not pool:
            return config.FALLBACK_PHOTO
        if len(pool) == 1:
            self._last_photo[cat] = pool[0]
            return pool[0]

        last = self._last_photo.get(cat)
        candidates = [fid for fid in pool if fid != last] or pool
        choice = random.choice(candidates)
        self._last_photo[cat] = choice
        return choice

    def get_photo_counts(self) -> dict[str, int]:
        return {c: len(self._photo_cache.get(c, [])) for c in VALID_PHOTO_CATEGORIES}

    async def add_photos_to_pool(self, category: str, file_ids: list[str]) -> int:
        cat = category.upper()
        if cat not in VALID_PHOTO_CATEGORIES or not file_ids:
            return 0
        # Deduplicate while preserving order
        existing = set(self._photo_cache[cat])
        new_ids = [fid for fid in file_ids if fid not in existing]
        if not new_ids:
            return 0

        self._photo_cache[cat].extend(new_ids)
        await self.photos.update_one(
            {"_id": cat},
            {"$addToSet": {"file_ids": {"$each": new_ids}}},
            upsert=True,
        )
        return len(new_ids)

    async def clear_photo_pool(self, category: str) -> None:
        cat = category.upper()
        if cat not in VALID_PHOTO_CATEGORIES:
            return
        self._photo_cache[cat] = []
        self._last_photo.pop(cat, None)
        await self.photos.delete_one({"_id": cat})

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
        # Update RAM cache immediately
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
