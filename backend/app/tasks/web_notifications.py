import inspect
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from redis.asyncio import Redis
from slugify import slugify
from sqlalchemy import select

from app.core.celery_config import celery_app
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.mongo import (
    close_mongo,
    get_activities_collection,
    get_membership_collection,
    get_notifications_collection,
    init_mongo,
)
from app.models import Tag, User, UserTag
from app.schemas.web_notification import WebNotificationType
from app.services.web_notification import WebNotificationService
from app.tasks.async_utils import run_celery_async

REMINDER_WINDOW_BEFORE = timedelta(minutes=settings.REMINDER_WINDOW_BEFORE_MINUTES)
REMINDER_WINDOW_AFTER = timedelta(minutes=settings.REMINDER_WINDOW_AFTER_MINUTES)
DEDUP_TTL_SECONDS = settings.NOTIFICATION_DEDUP_TTL_SECONDS
REMINDER_DEDUP_TTL_SECONDS = settings.REMINDER_DEDUP_TTL_SECONDS
_BATCH = settings.LIFECYCLE_BATCH_SIZE


async def _set_dedup(redis: Redis, key: str, ttl_seconds: int) -> bool:
    result = await redis.set(key, "1", ex=ttl_seconds, nx=True)
    return bool(result)


def _activity_title(activity: dict[str, Any]) -> str:
    return activity.get("title") or "Unnamed Activity"


async def async_check_activity_reminders(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    await init_mongo()
    created_count = 0
    try:
        activities_col = await get_activities_collection()
        membership_col = await get_membership_collection()
        notifications_col = await get_notifications_collection()

        start = now + REMINDER_WINDOW_BEFORE
        end = now + REMINDER_WINDOW_AFTER
        cursor = activities_col.find(
            {
                "status": "active",
                "date": {"$gte": start, "$lte": end},
            }
        )
        if inspect.isawaitable(cursor):
            cursor = await cursor
        activities = await cursor.to_list(length=_BATCH)

        async with AsyncSessionLocal() as db:
            for activity in activities:
                activity_id = activity["_id"]
                if not await _set_dedup(
                    redis,
                    f"web_reminded:{activity_id}",
                    REMINDER_DEDUP_TTL_SECONDS,
                ):
                    continue

                member_cursor = membership_col.find(
                    {"activity_id": activity_id, "status": "approved"},
                    {"user_id": 1},
                )
                if inspect.isawaitable(member_cursor):
                    member_cursor = await member_cursor
                memberships = await member_cursor.to_list(length=_BATCH)
                user_ids = {int(m["user_id"]) for m in memberships}
                if activity.get("creator_id") is not None:
                    user_ids.add(int(activity["creator_id"]))

                for user_id in user_ids:
                    notification = await WebNotificationService.create_notification(
                        user_id=user_id,
                        notification_type=WebNotificationType.activity_reminder,
                        title="Activity starts soon",
                        body=f"Activity '{_activity_title(activity)}' starts soon.",
                        data={
                            "activity_id": str(activity_id),
                            "starts_at": activity["date"].isoformat(),
                        },
                        collection=notifications_col,
                        db=db,
                    )
                    if notification is not None:
                        created_count += 1
        return created_count
    finally:
        await redis.aclose()
        await close_mongo()


@celery_app.task(bind=True)
def check_activity_reminders(self) -> int:
    return run_celery_async(async_check_activity_reminders())


async def async_notify_tag_matching_users(activity_id: str) -> int:
    if not ObjectId.is_valid(activity_id):
        return 0

    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    await init_mongo()
    created_count = 0
    try:
        activities_col = await get_activities_collection()
        notifications_col = await get_notifications_collection()
        activity = await activities_col.find_one({"_id": ObjectId(activity_id)})
        if not activity:
            return 0

        raw_tags = activity.get("tags") or []
        tag_slugs = [slugify(tag) for tag in raw_tags if str(tag).strip()]
        if not tag_slugs:
            return 0

        async with AsyncSessionLocal() as db:
            tags_result = await db.execute(select(Tag).where(Tag.slug.in_(tag_slugs)))
            tags = list(tags_result.scalars().all())
            if not tags:
                return 0

            tags_by_id = {tag.id: tag for tag in tags}
            tag_ids = list(tags_by_id)
            links_result = await db.execute(
                select(UserTag).where(UserTag.tag_id.in_(tag_ids))
            )
            links = list(links_result.scalars().all())
            if not links:
                return 0

            user_ids = {link.user_id for link in links}
            creator_id = activity.get("creator_id")
            if creator_id in user_ids:
                user_ids.remove(creator_id)
            if not user_ids:
                return 0

            users_result = await db.execute(
                select(User).where(User.id.in_(user_ids), User.is_active.is_(True))
            )
            active_user_ids = {user.id for user in users_result.scalars().all()}
            links_by_user: dict[int, list[str]] = {}
            for link in links:
                if link.user_id not in active_user_ids or link.user_id == creator_id:
                    continue
                tag = tags_by_id.get(link.tag_id)
                if tag is not None:
                    links_by_user.setdefault(link.user_id, []).append(tag.name)

            for user_id, matched_tags in links_by_user.items():
                if not await _set_dedup(
                    redis,
                    f"tag_match:{activity_id}:{user_id}",
                    DEDUP_TTL_SECONDS,
                ):
                    continue
                tag_list = ", ".join(sorted(set(matched_tags)))
                notification = await WebNotificationService.create_notification(
                    user_id=user_id,
                    notification_type=WebNotificationType.tag_match,
                    title="New activity matches your tags",
                    body=f"New activity '{_activity_title(activity)}' matches your favorite tags: {tag_list}.",
                    data={
                        "activity_id": str(activity["_id"]),
                        "matched_tags": sorted(set(matched_tags)),
                    },
                    collection=notifications_col,
                    db=db,
                )
                if notification is not None:
                    created_count += 1
        return created_count
    finally:
        await redis.aclose()
        await close_mongo()


@celery_app.task(bind=True)
def notify_tag_matching_users(self, activity_id: str) -> int:
    return run_celery_async(async_notify_tag_matching_users(activity_id))


MEMBERSHIP_TYPE_BY_CHANGE = {
    "applied": WebNotificationType.membership_request,
    "approved": WebNotificationType.membership_approved,
    "rejected": WebNotificationType.membership_rejected,
    "kicked": WebNotificationType.member_kicked,
}


def _membership_text(change_type: str, activity_title: str) -> tuple[str, str]:
    if change_type == "applied":
        return (
            "New membership request",
            f"A user wants to join your activity '{activity_title}'.",
        )
    if change_type == "approved":
        return (
            "Membership approved",
            f"Your request to join '{activity_title}' was approved.",
        )
    if change_type == "rejected":
        return (
            "Membership rejected",
            f"Your request to join '{activity_title}' was rejected.",
        )
    if change_type == "kicked":
        return ("Removed from activity", f"You were removed from '{activity_title}'.")
    return ("Membership update", f"Membership status changed for '{activity_title}'.")


async def async_notify_membership_change(
    *,
    recipient_user_id: int,
    activity_id: str,
    membership_id: str,
    change_type: str,
    actor_user_id: int | None = None,
) -> int:
    if change_type not in MEMBERSHIP_TYPE_BY_CHANGE:
        return 0
    if not ObjectId.is_valid(activity_id) or not ObjectId.is_valid(membership_id):
        return 0

    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    await init_mongo()
    try:
        if not await _set_dedup(
            redis,
            f"membership_notification:{change_type}:{membership_id}:{recipient_user_id}",
            DEDUP_TTL_SECONDS,
        ):
            return 0

        activities_col = await get_activities_collection()
        notifications_col = await get_notifications_collection()
        activity = await activities_col.find_one({"_id": ObjectId(activity_id)})
        activity_title = _activity_title(activity or {})
        title, body = _membership_text(change_type, activity_title)

        data: dict[str, Any] = {
            "activity_id": activity_id,
            "membership_id": membership_id,
        }
        if actor_user_id is not None:
            data["actor_user_id"] = actor_user_id

        async with AsyncSessionLocal() as db:
            notification = await WebNotificationService.create_notification(
                user_id=recipient_user_id,
                notification_type=MEMBERSHIP_TYPE_BY_CHANGE[change_type],
                title=title,
                body=body,
                data=data,
                collection=notifications_col,
                db=db,
            )
        return 1 if notification is not None else 0
    finally:
        await redis.aclose()
        await close_mongo()


@celery_app.task(bind=True)
def notify_membership_change_task(
    self,
    recipient_user_id: int,
    activity_id: str,
    membership_id: str,
    change_type: str,
    actor_user_id: int | None = None,
) -> int:
    return run_celery_async(
        async_notify_membership_change(
            recipient_user_id=recipient_user_id,
            activity_id=activity_id,
            membership_id=membership_id,
            change_type=change_type,
            actor_user_id=actor_user_id,
        )
    )


async def async_notify_activity_canceled(activity_id: str) -> int:
    if not ObjectId.is_valid(activity_id):
        return 0

    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    await init_mongo()
    created_count = 0
    try:
        activities_col = await get_activities_collection()
        membership_col = await get_membership_collection()
        notifications_col = await get_notifications_collection()
        activity = await activities_col.find_one({"_id": ObjectId(activity_id)})
        if not activity:
            return 0

        member_cursor = membership_col.find(
            {"activity_id": ObjectId(activity_id), "status": "approved"},
            {"user_id": 1},
        )
        if inspect.isawaitable(member_cursor):
            member_cursor = await member_cursor
        memberships = await member_cursor.to_list(length=_BATCH)
        creator_id = activity.get("creator_id")
        recipient_ids = {
            int(m["user_id"]) for m in memberships if m["user_id"] != creator_id
        }
        if not recipient_ids:
            return 0

        title = _activity_title(activity)
        async with AsyncSessionLocal() as db:
            for user_id in recipient_ids:
                if not await _set_dedup(
                    redis,
                    f"notification:activity_canceled:{activity_id}:{user_id}",
                    DEDUP_TTL_SECONDS,
                ):
                    continue
                notification = await WebNotificationService.create_notification(
                    user_id=user_id,
                    notification_type=WebNotificationType.activity_canceled,
                    title="Activity canceled",
                    body=f"Activity '{title}' was canceled.",
                    data={"activity_id": activity_id},
                    collection=notifications_col,
                    db=db,
                )
                if notification is not None:
                    created_count += 1
        return created_count
    finally:
        await redis.aclose()
        await close_mongo()


@celery_app.task(bind=True)
def notify_activity_canceled_task(self, activity_id: str) -> int:
    return run_celery_async(async_notify_activity_canceled(activity_id))
