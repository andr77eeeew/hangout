from datetime import datetime, timezone

from celery import Task
from sqlalchemy import update

from app.core.celery_config import celery_app
from app.tasks.async_utils import run_celery_async
from app.core.database import AsyncSessionLocal
from app.models.user import User


async def async_expire_temporary_bans(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            update(User)
            .where(
                User.is_banned.is_(True),
                User.banned_until.is_not(None),
                User.banned_until <= now,
            )
            .values(
                is_banned=False,
                unban_reason="Temporary ban expired",
                unbanned_at=now,
                unbanned_by_id=None,
                session_version=User.session_version + 1,
            )
        )
        await db.commit()
        return int(result.rowcount or 0)


@celery_app.task(bind=True)
def expire_temporary_bans(self: Task) -> int:
    return run_celery_async(async_expire_temporary_bans())
