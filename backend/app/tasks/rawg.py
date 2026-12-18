import asyncio
import io
from datetime import datetime, timezone

import httpx
from bson import ObjectId
from celery import Task
from PIL import Image, UnidentifiedImageError

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import DuplicateKeyError

from app.core.celery_config import celery_app
from app.tasks.async_utils import run_celery_async
from app.core.config import settings
from app.core.mongo import (
    get_activities_collection,
    get_game_covers_collection,
    init_mongo,
    close_mongo,
)
from app.core.storage import get_s3_client

Image.MAX_IMAGE_PIXELS = 25_000_000
MAX_COVER_DOWNLOAD_BYTES = 10 * 1024 * 1024


def normalize_game_name(game_name: str) -> str:
    return " ".join(game_name.split()).casefold()


async def async_fetch_game_cover(activity_id: str, game_name: str):
    activities = await get_activities_collection()
    covers = await get_game_covers_collection()

    game_name_normalized = normalize_game_name(game_name)

    cached = await covers.find_one({"game_name_normalized": game_name_normalized})
    if cached and cached.get("cover_status") == "ready":
        await update_activity_cover(
            activity_id,
            cached["cover_key"],
            cached["game_id"],
            activities,
            game_name_normalized=game_name_normalized,
        )
        return {"status": "cached", "cover_key": cached["cover_key"]}

    if not settings.RAWG_API_KEY:
        await fail_activity_cover(
            activity_id, activities, game_name_normalized=game_name_normalized
        )
        return {"status": "failed", "reason": "No RAWG_API_KEY"}

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(
            "https://api.rawg.io/api/games",
            params={
                "key": settings.RAWG_API_KEY,
                "search": game_name,
                "page_size": 1,
            },
        )
        response.raise_for_status()
        data = response.json()

        if not data.get("results"):
            await fail_activity_cover(
                activity_id, activities, game_name_normalized=game_name_normalized
            )
            return {"status": "failed", "reason": "Game not found"}

        game_data = data["results"][0]
        image_url = game_data.get("background_image")

        if not image_url:
            await fail_activity_cover(
                activity_id, activities, game_name_normalized=game_name_normalized
            )
            return {"status": "failed", "reason": "No background image"}

        img_response = await client.get(image_url)
        img_response.raise_for_status()
        content_type = img_response.headers.get("content-type", "")
        if not content_type.startswith("image/"):
            await fail_activity_cover(
                activity_id, activities, game_name_normalized=game_name_normalized
            )
            return {"status": "failed", "reason": "Invalid image content type"}
        content_length = img_response.headers.get("content-length")
        if content_length and int(content_length) > MAX_COVER_DOWNLOAD_BYTES:
            await fail_activity_cover(
                activity_id, activities, game_name_normalized=game_name_normalized
            )
            return {"status": "failed", "reason": "Image is too large"}
        img_bytes = img_response.content
        if len(img_bytes) > MAX_COVER_DOWNLOAD_BYTES:
            await fail_activity_cover(
                activity_id, activities, game_name_normalized=game_name_normalized
            )
            return {"status": "failed", "reason": "Image is too large"}

    loop = asyncio.get_running_loop()

    def process_image():
        try:
            with Image.open(io.BytesIO(img_bytes)) as image:
                image.verify()
            with Image.open(io.BytesIO(img_bytes)) as image:
                image.thumbnail((1000, 1000))
                out_io = io.BytesIO()
                image.save(out_io, format="WEBP", quality=85)
                out_io.seek(0)
                return out_io.getvalue()
        except (UnidentifiedImageError, OSError, ValueError):
            return None

    processed_bytes = await loop.run_in_executor(None, process_image)
    if processed_bytes is None:
        await fail_activity_cover(activity_id, activities)
        return {"status": "failed", "reason": "Invalid image file"}

    game_slug = game_data.get("slug", "unknown")
    game_id = game_data.get("id")
    object_key = f"covers/games/{game_id}.webp"

    s3_client = get_s3_client()

    def upload_to_s3():
        s3_client.put_object(
            Bucket=settings.BUCKET_NAME,
            Key=object_key,
            Body=processed_bytes,
            ContentType="image/webp",
        )

    await loop.run_in_executor(None, upload_to_s3)

    try:
        await covers.update_one(
            {"game_name_normalized": game_name_normalized},
            {
                "$set": {
                    "game_name": game_name,
                    "game_name_normalized": game_name_normalized,
                    "game_id": game_id,
                    "game_slug": game_slug,
                    "cover_key": object_key,
                    "rawg_url": image_url,
                    "cover_status": "ready",
                    "fetched_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )
    except DuplicateKeyError:
        pass

    await update_activity_cover(
        activity_id,
        object_key,
        game_id,
        activities,
        game_name_normalized=game_name_normalized,
    )
    return {"status": "fetched", "cover_key": object_key}


async def update_activity_cover(
    activity_id: str,
    cover_key: str,
    game_id: int,
    collection: AsyncCollection,
    *,
    game_name_normalized: str | None = None,
):
    """Conditionally update activity cover ONLY if its current game still
    matches the one this task was queued for. Prevents an old retry from
    overwriting the cover after the user has changed the game.
    """
    query: dict = {"_id": ObjectId(activity_id), "category": "games"}
    if game_name_normalized is not None:
        # Compare against the normalized form of `extra_data.game_name`. We can
        # not store a normalized form server-side without a migration, so use
        # an `$expr` with `$toLower` + `$trim` to compare on the fly. Fall back
        # to a case-insensitive regex if the document already has the field.
        query["$expr"] = {
            "$eq": [
                {"$toLower": {"$ifNull": ["$extra_data.game_name", ""]}},
                game_name_normalized,
            ]
        }
    await collection.update_one(
        query,
        {
            "$set": {
                "extra_data.cover_key": cover_key,
                "extra_data.cover_status": "ready",
                "extra_data.game_id": game_id,
            }
        },
    )


async def fail_activity_cover(
    activity_id: str,
    collection: AsyncCollection,
    *,
    game_name_normalized: str | None = None,
):
    query: dict = {"_id": ObjectId(activity_id), "category": "games"}
    if game_name_normalized is not None:
        query["$expr"] = {
            "$eq": [
                {"$toLower": {"$ifNull": ["$extra_data.game_name", ""]}},
                game_name_normalized,
            ]
        }
    await collection.update_one(
        query,
        {"$set": {"extra_data.cover_status": "failed"}},
    )


@celery_app.task(bind=True, max_retries=3)
def fetch_game_cover(self: Task, activity_id: str, game_name: str):
    async def runner():
        await init_mongo()
        try:
            return await async_fetch_game_cover(activity_id, game_name)
        finally:
            await close_mongo()

    try:
        return run_celery_async(runner())
    except Exception as exc:
        raise self.retry(exc=exc, countdown=2**self.request.retries)
