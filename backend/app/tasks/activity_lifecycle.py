import inspect
import logging
from datetime import datetime, timedelta, timezone

from celery import Task
from pymongo.asynchronous.collection import AsyncCollection
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.celery_config import celery_app
from app.core.config import settings
from app.tasks.async_utils import run_celery_async
from app.core.database import AsyncSessionLocal
from app.core.mongo import (
    close_mongo,
    get_activities_collection,
    get_membership_collection,
    init_mongo,
)
from app.models.user import User
from app.schemas.activity import ActivityStatus

logger = logging.getLogger(__name__)


async def _count_attendance_once(
    *,
    activity: dict,
    activities_col: AsyncCollection,
    membership_col: AsyncCollection,
    db: AsyncSession,
    now: datetime,
) -> None:
    activity_id = activity["_id"]
    locked = await activities_col.find_one_and_update(
        {
            "_id": activity_id,
            "attendance_counted_at": {"$exists": False},
        },
        {"$set": {"attendance_counting_started_at": now, "updated_at": now}},
    )
    if locked is None:
        return

    memberships_cursor = membership_col.find(
        {"activity_id": activity_id, "status": "approved"}
    )
    if inspect.isawaitable(memberships_cursor):
        memberships_cursor = await memberships_cursor
    memberships = await memberships_cursor.to_list(
        length=settings.LIFECYCLE_BATCH_SIZE
    )

    # Creator already gets +1 to created_activities_count at create time;
    # exclude them from visited_activities_count so the two counters stay
    # semantically distinct.
    creator_id = activity.get("creator_id")
    user_ids = [
        int(m["user_id"]) for m in memberships if m["user_id"] != creator_id
    ]

    if user_ids:
        await db.execute(
            update(User)
            .where(User.id.in_(user_ids))
            .values(visited_activities_count=User.visited_activities_count + 1)
        )
        await db.commit()
    # mark attendance for ALL approved members (including creator) so the
    # consistency task and downstream reads see a stable per-member flag.
    await membership_col.update_many(
        {"activity_id": activity_id, "status": "approved"},
        {"$set": {"attended_at": now}},
    )

    await activities_col.update_one(
        {"_id": activity_id, "attendance_counted_at": {"$exists": False}},
        {
            "$set": {"attendance_counted_at": now, "updated_at": now},
            "$unset": {"attendance_counting_started_at": ""},
        },
    )


async def async_update_activity_lifecycle_statuses(
    *,
    activities_col: AsyncCollection,
    membership_col: AsyncCollection,
    db: AsyncSession,
    now: datetime | None = None,
) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    result = {"started": 0, "ended": 0, "archived": 0}

    start_result = await activities_col.update_many(
        {"status": ActivityStatus.active.value, "date": {"$lte": now}},
        {
            "$set": {
                "status": ActivityStatus.started.value,
                "started_at": now,
                "updated_at": now,
            }
        },
    )
    result["started"] = getattr(start_result, "modified_count", 0) or 0

    ending_cursor = activities_col.find(
        {
            "status": ActivityStatus.started.value,
            "$or": [
                {"end_date": {"$lte": now}},
                {
                    "end_date": {"$exists": False},
                    "date": {"$lte": now - timedelta(hours=2)},
                },
            ],
        }
    )
    if inspect.isawaitable(ending_cursor):
        ending_cursor = await ending_cursor
    ending_activities = await ending_cursor.to_list(
        length=settings.LIFECYCLE_BATCH_SIZE
    )
    for activity in ending_activities:
        try:
            effective_end = activity.get("end_date") or activity["date"] + timedelta(
                hours=2
            )
            if effective_end > now:
                continue
            updated = await activities_col.find_one_and_update(
                {"_id": activity["_id"], "status": ActivityStatus.started.value},
                {
                    "$set": {
                        "status": ActivityStatus.ended.value,
                        "ended_at": now,
                        "updated_at": now,
                    }
                },
            )
            if updated is None:
                continue
            result["ended"] += 1
            await _count_attendance_once(
                activity=activity,
                activities_col=activities_col,
                membership_col=membership_col,
                db=db,
                now=now,
            )
        except Exception as exc:
            # Isolate per-activity failures so one bad row doesn't abort the
            # whole batch. Rollback the SQL session to clear any half-applied
            # state from `_count_attendance_once`.
            logger.exception(
                "lifecycle: failed to finalize activity %s: %s",
                activity.get("_id"),
                exc,
            )
            try:
                await db.rollback()
            except Exception:
                pass

    archive_before = now - timedelta(hours=24)
    archive_result = await activities_col.update_many(
        {"status": ActivityStatus.ended.value, "ended_at": {"$lte": archive_before}},
        {
            "$set": {
                "status": ActivityStatus.archived.value,
                "archived_at": now,
                "updated_at": now,
            }
        },
    )
    result["archived"] = getattr(archive_result, "modified_count", 0) or 0
    return result


@celery_app.task(bind=True)
def update_activity_lifecycle_statuses(self: Task) -> dict[str, int]:
    async def runner() -> dict[str, int]:
        await init_mongo()
        try:
            activities_col = await get_activities_collection()
            membership_col = await get_membership_collection()
            async with AsyncSessionLocal() as db:
                return await async_update_activity_lifecycle_statuses(
                    activities_col=activities_col,
                    membership_col=membership_col,
                    db=db,
                )
        finally:
            await close_mongo()

    return run_celery_async(runner())
