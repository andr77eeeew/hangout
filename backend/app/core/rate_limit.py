import hashlib
import logging

from fastapi import HTTPException
from redis.asyncio import Redis

logger = logging.getLogger(__name__)


def _safe_key_label(key: str) -> str:
    prefix = key.rsplit(":", 1)[0]
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}:sha256:{digest}"


async def rate_limit(redis: Redis, key: str, limit: int, window: int) -> None:
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window, nx=True)
            results = await pipe.execute()

        count = int(results[0])
        if count > limit:
            logger.warning(
                "Rate limit exceeded for key %s: %s > %s",
                _safe_key_label(key),
                count,
                limit,
            )
            raise HTTPException(status_code=429, detail="Too many requests")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Redis rate limiting error for key %s: %s", _safe_key_label(key), e
        )
