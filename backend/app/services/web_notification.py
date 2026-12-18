import inspect
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException, status
from pymongo.asynchronous.collection import AsyncCollection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification_preferences import NotificationPreferences
from app.core.config import settings
from app.schemas.web_notification import (
    MarkAllReadResponse,
    WebNotificationFeed,
    WebNotificationPriority,
    WebNotificationResponse,
    WebNotificationType,
)


class WebNotificationService:
    @staticmethod
    def _default_ttl_days() -> int:
        return settings.NOTIFICATION_DEFAULT_TTL_DAYS

    PREFERENCE_BY_TYPE: dict[WebNotificationType, str | None] = {
        WebNotificationType.membership_request: "membership_updates",
        WebNotificationType.membership_approved: "membership_updates",
        WebNotificationType.membership_rejected: "membership_updates",
        # member_kicked is intentionally mandatory: kicked user must always be informed.
        WebNotificationType.member_kicked: None,
        WebNotificationType.activity_reminder: "activity_reminders",
        # activity_canceled is mandatory: participants must learn the activity is off.
        WebNotificationType.activity_canceled: None,
        WebNotificationType.tag_match: "tag_subscriptions",
        # report outcomes are mandatory for the reported user / reporter.
        WebNotificationType.report_resolved: None,
        WebNotificationType.report_dismissed: None,
        WebNotificationType.system: None,
    }

    @staticmethod
    async def _is_enabled_for_user(
        *,
        user_id: int,
        notification_type: WebNotificationType,
        db: AsyncSession | None,
    ) -> bool:
        preference_field = WebNotificationService.PREFERENCE_BY_TYPE.get(
            notification_type
        )
        if preference_field is None or db is None:
            return True
        result = await db.execute(
            select(NotificationPreferences).where(
                NotificationPreferences.user_id == user_id
            )
        )
        preferences = result.scalar_one_or_none()
        if inspect.isawaitable(preferences):
            preferences = await preferences
        if preferences is None or not isinstance(preferences, NotificationPreferences):
            return True
        return bool(getattr(preferences, preference_field, True))

    @staticmethod
    async def create_notification(
        *,
        user_id: int,
        notification_type: WebNotificationType,
        title: str,
        body: str,
        collection: AsyncCollection,
        db: AsyncSession | None = None,
        data: dict[str, Any] | None = None,
        priority: WebNotificationPriority = WebNotificationPriority.normal,
        ttl_days: int | None = None,
    ) -> WebNotificationResponse | None:
        if not await WebNotificationService._is_enabled_for_user(
            user_id=user_id, notification_type=notification_type, db=db
        ):
            return None

        now = datetime.now(timezone.utc)
        ttl = ttl_days or WebNotificationService._default_ttl_days()
        doc = {
            "user_id": user_id,
            "type": notification_type.value,
            "title": title,
            "body": body,
            "data": data or {},
            "priority": priority.value,
            "channel": "web",
            "read_at": None,
            "deleted_at": None,
            "created_at": now,
            "expires_at": now + timedelta(days=ttl),
        }
        insert_result = collection.insert_one(doc)
        if inspect.isawaitable(insert_result):
            insert_result = await insert_result
        doc["_id"] = insert_result.inserted_id
        return WebNotificationResponse(**doc)

    @staticmethod
    async def list_notifications(
        *,
        user_id: int,
        collection: AsyncCollection,
        limit: int = 20,
        cursor: str | None = None,
        unread_only: bool = False,
    ) -> WebNotificationFeed:
        limit = max(1, min(limit, 100))
        query: dict[str, Any] = {"user_id": user_id, "deleted_at": None}
        if unread_only:
            query["read_at"] = None
        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            query["_id"] = {"$lt": ObjectId(cursor)}

        docs = await (
            collection.find(query)
            .sort("_id", -1)
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )
        has_more = len(docs) > limit
        page_docs = docs[:limit]
        next_cursor = str(page_docs[-1]["_id"]) if has_more and page_docs else None
        return WebNotificationFeed(
            items=[WebNotificationResponse(**doc) for doc in page_docs],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    @staticmethod
    async def unread_count(*, user_id: int, collection: AsyncCollection) -> int:
        return await collection.count_documents(
            {"user_id": user_id, "read_at": None, "deleted_at": None}
        )

    @staticmethod
    async def mark_read(
        *, user_id: int, notification_id: str, collection: AsyncCollection
    ) -> None:
        if not ObjectId.is_valid(notification_id):
            raise HTTPException(status_code=400, detail="Invalid notification id")
        now = datetime.now(timezone.utc)
        result = await collection.update_one(
            {
                "_id": ObjectId(notification_id),
                "user_id": user_id,
                "deleted_at": None,
            },
            {"$set": {"read_at": now}},
        )
        if result.matched_count == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notification not found",
            )

    @staticmethod
    async def mark_all_read(
        *, user_id: int, collection: AsyncCollection
    ) -> MarkAllReadResponse:
        now = datetime.now(timezone.utc)
        result = await collection.update_many(
            {"user_id": user_id, "read_at": None, "deleted_at": None},
            {"$set": {"read_at": now}},
        )
        return MarkAllReadResponse(updated_count=int(result.modified_count or 0))

    @staticmethod
    async def delete_notification(
        *, user_id: int, notification_id: str, collection: AsyncCollection
    ) -> None:
        if not ObjectId.is_valid(notification_id):
            raise HTTPException(status_code=400, detail="Invalid notification id")
        now = datetime.now(timezone.utc)
        result = await collection.update_one(
            {
                "_id": ObjectId(notification_id),
                "user_id": user_id,
                "deleted_at": None,
            },
            {"$set": {"deleted_at": now}},
        )
        if result.matched_count == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notification not found",
            )
