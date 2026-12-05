import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta

from motor.motor_asyncio import AsyncIOMotorClient

import config


def normalize(text):
    """Unicode-aware normalization; retains Hindi and other non-Latin letters."""
    chars = []
    for char in (text or "").casefold():
        category = unicodedata.category(char)
        chars.append(char if category[0] in ("L", "N", "M") else " ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


DEFAULT_SETTINGS = {
    "poster_enabled": True,
    "caption_format": config.DEFAULT_CAPTION,
    "watermark_text": config.CUSTOM_WATERMARK,
    "caption_hyperlink": "",
    "shortener_enabled": False,
    "shortener_domain": "",
    "shortener_api": "",
    "shortener_time": 12,                       # hours
    "autodelete_enabled": True,
    "autodelete_time": config.PM_DELETE_TIME,   # seconds
    "group_clean_time": config.GROUP_DELETE_TIME,  # seconds, 0 = off
    "fsub_enabled": False,
    "fsub_channel": "",
    "fsub_group": "",
    "fsub_channel_mode": "join",
    "fsub_group_mode": "join",
    "fsub_channel_link": "",
    "fsub_group_link": "",
}


class Database:
    def __init__(self):
        self.client = AsyncIOMotorClient(config.MONGO_URI)
        self.db = self.client[config.DB_NAME]
        self.movies = self.db.movies
        self.users = self.db.users
        self.settings = self.db.settings
        self.searches = self.db.searches
        self.tokens = self.db.tokens
        self.requests = self.db.requests
        self.favorites = self.db.favorites
        self.events = self.db.events
        self.stream_tokens = self.db.stream_tokens
        self.fsub_requests = self.db.fsub_requests
        self.stream_usage = self.db.stream_usage
        self._cache = None

    async def init(self):
        await self.movies.create_index("file_unique_id", unique=True)
        await self.movies.create_index("search_name")
        await self.users.create_index("user_id", unique=True)
        await self.searches.create_index("created_at", expireAfterSeconds=2 * 86400)
        await self.tokens.create_index("expire_at", expireAfterSeconds=0)
        await self.requests.create_index("created_at", expireAfterSeconds=30 * 86400)
        await self.requests.create_index([("status", 1), ("created_at", -1)])
        await self.favorites.create_index([("user_id", 1), ("file_unique_id", 1)], unique=True)
        await self.events.create_index("created_at", expireAfterSeconds=90 * 86400)
        await self.stream_tokens.create_index("expire_at", expireAfterSeconds=0)
        await self.fsub_requests.create_index("created_at", expireAfterSeconds=30 * 86400)
        await self.stream_usage.create_index("created_at", expireAfterSeconds=120 * 86400)
        await self.fsub_requests.create_index([("chat_id", 1), ("user_id", 1)], unique=True)

    # ------------------------------------------------------------ movies
    async def save_movie(self, data):
        doc = dict(data)
        doc["search_name"] = normalize(doc.get("clean_name", ""))
        doc["added_at"] = datetime.utcnow()
        source_fields = {k: doc[k] for k in ("source_chat_id", "source_message_id") if k in doc}
        insert_doc = {k: v for k, v in doc.items() if k not in source_fields}
        update = {"$setOnInsert": insert_doc}
        if source_fields:
            update["$set"] = source_fields
        res = await self.movies.update_one(
            {"file_unique_id": doc["file_unique_id"]}, update, upsert=True
        )
        return res.upserted_id is not None

    async def get_movie(self, file_unique_id):
        return await self.movies.find_one({"file_unique_id": file_unique_id})

    async def set_thumb_cache(self, file_unique_id, thumb_file_id, wm_key):
        await self.movies.update_one(
            {"file_unique_id": file_unique_id},
            {"$set": {"thumb_file_id": thumb_file_id, "thumb_wm": wm_key}},
        )

    async def count_movies(self):
        return await self.movies.count_documents({})

    async def search_movies(self, query, season=None, limit=200):
        phrase = normalize(query)
        tokens = phrase.split()
        if not tokens:
            return []
        pattern = "^" + "".join(f"(?=.*{re.escape(t)})" for t in tokens)
        docs = await self.movies.find({"search_name": {"$regex": pattern}}).limit(5000).to_list(5000)
        phrase_re = re.compile(rf"(?:^| ){re.escape(phrase)}(?: |$)")
        scored = []
        for d in docs:
            name = d.get("search_name", "")
            score = 0.0
            if phrase_re.search(name):
                score += 100            # exact phrase
            if name.startswith(phrase):
                score += 20
            if season is not None and d.get("season") == season:
                score += 60             # exact season
            score -= len(name) * 0.01   # shorter / closer names first
            scored.append((score, d))
        scored.sort(key=lambda x: (-x[0], x[1].get("clean_name", ""), x[1].get("quality", "")))
        return [d for _, d in scored[:limit]]

    # ------------------------------------------------------------ users
    async def add_user(self, user_id, name=""):
        res = await self.users.update_one(
            {"user_id": user_id},
            {"$set": {"name": name}, "$setOnInsert": {"joined": datetime.utcnow()}},
            upsert=True,
        )
        return res.upserted_id is not None

    async def remove_user(self, user_id):
        await self.users.delete_one({"user_id": user_id})

    async def count_users(self):
        return await self.users.count_documents({})

    async def all_user_ids(self):
        docs = await self.users.find({}, {"user_id": 1}).to_list(None)
        return [d["user_id"] for d in docs]

    async def is_verified(self, user_id):
        u = await self.users.find_one({"user_id": user_id}, {"verified_until": 1})
        return bool(u and u.get("verified_until") and u["verified_until"] > datetime.utcnow())

    async def set_verified(self, user_id, hours):
        await self.users.update_one(
            {"user_id": user_id},
            {"$set": {"verified_until": datetime.utcnow() + timedelta(hours=hours)}},
            upsert=True,
        )

    async def create_token(self, user_id, payload):
        token = secrets.token_urlsafe(9)
        await self.tokens.insert_one(
            {"_id": token, "user_id": user_id, "payload": payload,
             "expire_at": datetime.utcnow() + timedelta(hours=2)}
        )
        return token

    async def consume_token(self, token):
        return await self.tokens.find_one_and_delete({"_id": token})

    async def create_stream_token(self, user_id, file_unique_id):
        """Create a high-entropy bearer URL for a time-limited web playback session."""
        token = secrets.token_urlsafe(32)
        await self.stream_tokens.insert_one({
            "_id": token, "user_id": user_id, "file_unique_id": file_unique_id,
            "expire_at": datetime.utcnow() + timedelta(hours=config.STREAM_TOKEN_HOURS),
            "created_at": datetime.utcnow(),
        })
        return token

    async def get_stream_token(self, token):
        return await self.stream_tokens.find_one({
            "_id": token, "expire_at": {"$gt": datetime.utcnow()}
        })


    async def siblings(self, search_name, limit=12):
        """Other video files of the same title (different quality) for the player's quality switch."""
        return await self.movies.find({"search_name": search_name, "is_video": True}).limit(limit).to_list(limit)

    async def add_stream_bytes(self, n):
        month = datetime.utcnow().strftime("%Y-%m")
        await self.stream_usage.update_one(
            {"_id": month}, {"$inc": {"bytes": int(n)}, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True)

    async def stream_bytes_month(self):
        doc = await self.stream_usage.find_one({"_id": datetime.utcnow().strftime("%Y-%m")})
        return int(doc.get("bytes", 0)) if doc else 0

    # ------------------------------------------------------------ force-sub join requests
    async def record_fsub_request(self, chat_id, user_id):
        """Record Telegram's genuine ChatJoinRequest update for request-only gates."""
        await self.fsub_requests.update_one(
            {"chat_id": int(chat_id), "user_id": int(user_id)},
            {"$set": {"created_at": datetime.utcnow()}},
            upsert=True,
        )

    async def has_fsub_request(self, chat_id, user_id):
        return bool(await self.fsub_requests.find_one({
            "chat_id": int(chat_id), "user_id": int(user_id)
        }))

    # ------------------------------------------------------------ searches / requests
    async def save_search(self, user_id, query, items):
        sid = uuid.uuid4().hex[:10]
        await self.searches.insert_one(
            {"_id": sid, "user_id": user_id, "query": query, "items": items,
             "created_at": datetime.utcnow()}
        )
        return sid

    async def get_search(self, sid):
        return await self.searches.find_one({"_id": sid})

    async def save_request(self, user_id, title, date_text, query):
        existing = await self.requests.find_one({
            "user_id": user_id, "title_key": normalize(title),
            "status": {"$in": ["pending", "approved"]},
        })
        if existing:
            return existing["_id"]
        rid = uuid.uuid4().hex[:10]
        await self.requests.insert_one({
            "_id": rid, "user_id": user_id, "title": title, "title_key": normalize(title),
            "date": date_text, "query": query, "sent": False, "status": "pending",
            "created_at": datetime.utcnow(),
        })
        return rid

    async def get_request(self, rid):
        return await self.requests.find_one({"_id": rid})

    async def mark_request_sent(self, rid):
        await self.requests.update_one({"_id": rid}, {"$set": {"sent": True}})

    async def update_request_status(self, rid, status, admin_id):
        return await self.requests.update_one(
            {"_id": rid, "$or": [{"status": "pending"}, {"status": {"$exists": False}}]},
            {"$set": {"status": status, "handled_by": admin_id, "handled_at": datetime.utcnow()}},
        )

    async def list_requests(self, status="pending", limit=25):
        query = {"$or": [{"status": status}, {"status": {"$exists": False}}]} if status == "pending" else {"status": status}
        return await self.requests.find(query).sort("created_at", -1).limit(limit).to_list(limit)

    async def list_user_requests(self, user_id, limit=20):
        return await self.requests.find({"user_id": user_id}).sort("created_at", -1).limit(limit).to_list(limit)

    # ------------------------------------------------------------ favorites / analytics
    async def toggle_favorite(self, user_id, file_unique_id):
        key = {"user_id": user_id, "file_unique_id": file_unique_id}
        existing = await self.favorites.find_one(key)
        if existing:
            await self.favorites.delete_one(key)
            return False
        movie = await self.get_movie(file_unique_id)
        if not movie:
            return None
        await self.favorites.update_one(key, {"$setOnInsert": {
            **key, "title": movie.get("clean_name", "Unknown"),
            "quality": movie.get("quality", ""), "created_at": datetime.utcnow(),
        }}, upsert=True)
        return True

    async def list_favorites(self, user_id, limit=30):
        return await self.favorites.find({"user_id": user_id}).sort("created_at", -1).limit(limit).to_list(limit)

    async def track_event(self, event):
        day = datetime.utcnow().strftime("%Y-%m-%d")
        await self.events.update_one(
            {"_id": f"{day}:{event}"},
            {"$inc": {"count": 1}, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True,
        )

    async def analytics(self, days=7):
        start = (datetime.utcnow() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        docs = await self.events.find({"_id": {"$gte": f"{start}:"}}).to_list(500)
        totals = {}
        for doc in docs:
            event = doc["_id"].split(":", 1)[-1]
            totals[event] = totals.get(event, 0) + doc.get("count", 0)
        return totals

    # ------------------------------------------------------------ settings
    async def get_settings(self):
        if self._cache is None:
            doc = await self.settings.find_one({"_id": "bot_settings"}) or {}
            doc.pop("_id", None)
            self._cache = {**DEFAULT_SETTINGS, **doc}
        return dict(self._cache)

    async def set_setting(self, key, value):
        if key not in DEFAULT_SETTINGS:
            raise KeyError(key)
        await self.settings.update_one({"_id": "bot_settings"}, {"$set": {key: value}}, upsert=True)
        self._cache = None


db = Database()
