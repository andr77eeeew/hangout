import asyncio
import logging
from collections.abc import Awaitable
from typing import TypeVar

from app.core.database import engine

T = TypeVar("T")

logger = logging.getLogger(__name__)


async def dispose_async_resources() -> None:
    await engine.dispose()


def run_celery_async(coro: Awaitable[T]) -> T:
    async def runner() -> T:
        try:
            return await coro
        finally:
            await dispose_async_resources()

    return asyncio.run(runner())


def schedule_orphan_s3_cleanup(object_key: str) -> None:
    """Best-effort delegation of orphan-S3-object cleanup to a Celery task.

    Used when the request-time S3 cleanup fails after a DB write fails. We avoid
    coupling profile.py to Celery taxonomy by importing lazily.
    """
    try:
        from app.tasks.s3_cleanup import delete_orphan_s3_object

        delete_orphan_s3_object.delay(object_key)
    except Exception as exc:
        logger.error(
            "Failed to schedule orphan S3 cleanup for %s: %s", object_key, exc
        )

