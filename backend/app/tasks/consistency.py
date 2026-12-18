import logging
from collections import Counter
from typing import Any

from bson import ObjectId
from celery import Task
from pymongo.asynchronous.collection import AsyncCollection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.celery_config import celery_app
from app.tasks.async_utils import run_celery_async
from app.core.database import AsyncSessionLocal
from app.core.mongo import (
    close_mongo,
    get_activities_collection,
    get_membership_collection,
    init_mongo,
)
from app.models.user import User

logger = logging.getLogger(__name__)

InconsistencyRecord = dict[str, Any]


async def _collect_all(
    collection: AsyncCollection,
    query: dict[str, Any] | None = None,
    *,
    batch_size: int = 1000,
) -> list[dict[str, Any]]:
    query = dict(query or {})
    collected: list[dict[str, Any]] = []
    last_id: ObjectId | None = None

    while True:
        page_query = dict(query)
        if last_id is not None:
            page_query["_id"] = {"$gt": last_id}

        cursor = collection.find(page_query).sort("_id", 1).limit(batch_size)
        page = await cursor.to_list(length=batch_size)
        if not page:
            break

        collected.extend(page)
        last_id = page[-1].get("_id")
        if len(page) < batch_size or last_id is None:
            break

    return collected


async def _load_user_counters(db: AsyncSession) -> dict[int, dict[str, int]]:
    result = await db.execute(
        select(User.id, User.created_activities_count, User.visited_activities_count)
    )
    rows = result.all()
    return {
        int(user_id): {
            "created": int(created_count or 0),
            "visited": int(visited_count or 0),
        }
        for user_id, created_count, visited_count in rows
    }


def _record(record_type: str, **payload: Any) -> InconsistencyRecord:
    return {"type": record_type, "severity": "error", **payload}


async def async_check_consistency(
    db: AsyncSession,
    activities_col: AsyncCollection,
    membership_col: AsyncCollection,
) -> list[InconsistencyRecord]:
    """Run read-only hybrid Postgres/Mongo consistency checks."""
    users_counters = await _load_user_counters(db)
    user_ids = set(users_counters)

    activities = await _collect_all(activities_col, {})
    memberships = await _collect_all(membership_col, {})

    records: list[InconsistencyRecord] = []
    activity_ids = {activity["_id"] for activity in activities}

    for activity in activities:
        creator_id = activity.get("creator_id")
        if creator_id not in user_ids:
            records.append(
                _record(
                    "activity_creator_missing",
                    activity_id=str(activity.get("_id")),
                    creator_id=creator_id,
                )
            )

    approved_counts: Counter[ObjectId] = Counter()
    for membership in memberships:
        activity_id = membership.get("activity_id")
        user_id = membership.get("user_id")

        if activity_id not in activity_ids:
            records.append(
                _record(
                    "membership_activity_missing",
                    membership_id=str(membership.get("_id")),
                    activity_id=str(activity_id),
                    user_id=user_id,
                )
            )

        if user_id not in user_ids:
            records.append(
                _record(
                    "membership_user_missing",
                    membership_id=str(membership.get("_id")),
                    activity_id=str(activity_id),
                    user_id=user_id,
                )
            )

        if membership.get("status") == "approved" and activity_id is not None:
            approved_counts[activity_id] += 1

    created_activity_counts: Counter[int] = Counter()
    visited_activity_counts: Counter[int] = Counter()
    for activity in activities:
        activity_id = activity.get("_id")
        current_members = int(activity.get("current_members") or 0)
        approved_count = approved_counts.get(activity_id, 0)
        if current_members != approved_count:
            records.append(
                _record(
                    "activity_current_members_mismatch",
                    activity_id=str(activity_id),
                    expected=approved_count,
                    actual=current_members,
                )
            )

        if activity.get("creator_id") in user_ids:
            created_activity_counts[int(activity["creator_id"])] += 1

    for membership in memberships:
        user_id = membership.get("user_id")
        if user_id in user_ids and membership.get("attended_at") is not None:
            visited_activity_counts[int(user_id)] += 1

    for user_id, counters in users_counters.items():
        actual_created = created_activity_counts.get(user_id, 0)
        if counters["created"] != actual_created:
            records.append(
                _record(
                    "user_created_activities_count_mismatch",
                    user_id=user_id,
                    expected=actual_created,
                    actual=counters["created"],
                )
            )

        actual_visited = visited_activity_counts.get(user_id, 0)
        if counters["visited"] != actual_visited:
            records.append(
                _record(
                    "user_visited_activities_count_mismatch",
                    user_id=user_id,
                    expected=actual_visited,
                    actual=counters["visited"],
                )
            )

    for record in records:
        logger.warning("Consistency inconsistency found: %s", record)

    return records


@celery_app.task(bind=True)
def check_consistency(self: Task) -> list[InconsistencyRecord]:
    async def runner() -> list[InconsistencyRecord]:
        await init_mongo()
        try:
            activities_col = await get_activities_collection()
            membership_col = await get_membership_collection()
            async with AsyncSessionLocal() as db:
                return await async_check_consistency(
                    db=db,
                    activities_col=activities_col,
                    membership_col=membership_col,
                )
        finally:
            await close_mongo()

    return run_celery_async(runner())
