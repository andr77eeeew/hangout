from fastapi import HTTPException
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError
from starlette.status import HTTP_503_SERVICE_UNAVAILABLE

from app.core.config import settings

_mongo_client: AsyncMongoClient | None = None
_mongo_db: AsyncDatabase | None = None


async def init_mongo() -> None:
    global _mongo_client, _mongo_db

    if not settings.MONGO_URL:
        raise RuntimeError("MONGO_URL is not configured")

    _mongo_client = AsyncMongoClient(settings.MONGO_URL, tz_aware=True)
    _mongo_db = _mongo_client.get_default_database()

    try:
        await _mongo_db.command("ping")
    except PyMongoError:
        await _mongo_client.aclose()
        _mongo_client = None
        _mongo_db = None
        raise


async def close_mongo():
    global _mongo_client, _mongo_db

    if _mongo_client is not None:
        await _mongo_client.aclose()

    _mongo_client = None
    _mongo_db = None


async def get_mongo_db() -> AsyncDatabase:
    if _mongo_db is None:
        raise HTTPException(
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
            detail="Mongo DB is unavailable",
        )
    return _mongo_db


async def get_activities_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["activities"]


async def get_chat_messages_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["chat_messages"]


async def ensure_activities_indexes() -> None:
    collection = await get_activities_collection()
    await collection.create_index([("status", ASCENDING), ("_id", DESCENDING)])
    await collection.create_index(
        [("status", ASCENDING), ("category", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index(
        [("status", ASCENDING), ("format", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index(
        [("tags", ASCENDING), ("status", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index([("date", ASCENDING), ("status", ASCENDING)])
    await collection.create_index([("status", ASCENDING), ("date", ASCENDING)])
    await collection.create_index([("status", ASCENDING), ("end_date", ASCENDING)])
    await collection.create_index([("status", ASCENDING), ("ended_at", ASCENDING)])
    await collection.create_index([("creator_id", ASCENDING), ("_id", DESCENDING)])
    await collection.create_index(
        [("creator_id", ASCENDING), ("status", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index(
        [("creator_id", ASCENDING), ("status", ASCENDING), ("date", ASCENDING)]
    )
    await collection.create_index(
        [("status", ASCENDING), ("date", ASCENDING), ("end_date", ASCENDING)]
    )


async def ensure_chat_messages_indexes() -> None:
    collection = await get_chat_messages_collection()
    await collection.create_index([("activity_id", ASCENDING), ("_id", DESCENDING)])
    await collection.create_index([("activity_id", ASCENDING)])


async def ensure_membership_indexes() -> None:
    collection = await get_membership_collection()
    await collection.create_index(
        [("activity_id", ASCENDING), ("user_id", ASCENDING)],
        unique=True,
        partialFilterExpression={"status": {"$in": ["pending", "approved"]}},
    )
    await collection.create_index([("activity_id", ASCENDING), ("status", ASCENDING)])
    await collection.create_index([("user_id", ASCENDING), ("status", ASCENDING)])
    await collection.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING), ("activity_id", ASCENDING)]
    )


async def ensure_game_covers_indexes() -> None:
    collection = await get_game_covers_collection()
    index_info = await collection.index_information()
    if isinstance(index_info, dict):
        for index_name, spec in index_info.items():
            key = spec.get("key") or []
            is_unique = bool(spec.get("unique"))
            if index_name != "_id_" and is_unique and key == [("game_id", ASCENDING)]:
                await collection.drop_index(index_name)

    await collection.create_index([("game_name_normalized", ASCENDING)], unique=True)
    await collection.create_index([("game_id", ASCENDING)])


async def ensure_notifications_indexes() -> None:
    collection = await get_notifications_collection()
    await collection.create_index(
        [("user_id", ASCENDING), ("deleted_at", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index(
        [("user_id", ASCENDING), ("read_at", ASCENDING), ("deleted_at", ASCENDING)]
    )
    await collection.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)


async def ensure_reports_indexes() -> None:
    collection = await get_reports_collection()
    await collection.create_index([("status", ASCENDING), ("_id", DESCENDING)])
    await collection.create_index(
        [("reported_user_id", ASCENDING), ("_id", DESCENDING)]
    )
    await collection.create_index(
        [
            ("reporter_id", ASCENDING),
            ("reported_user_id", ASCENDING),
            ("status", ASCENDING),
        ]
    )
    await collection.create_index([("moderator_id", ASCENDING), ("status", ASCENDING)])


async def ensure_mongo_indexes() -> None:
    await ensure_activities_indexes()
    await ensure_chat_messages_indexes()
    await ensure_membership_indexes()
    await ensure_game_covers_indexes()
    await ensure_reports_indexes()
    await ensure_notifications_indexes()


async def get_membership_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["membership"]


async def get_game_covers_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["game_covers"]


async def get_reports_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["reports"]


async def get_notifications_collection() -> AsyncCollection:
    db = await get_mongo_db()
    return db["notifications"]
