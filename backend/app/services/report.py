from datetime import datetime, timezone
from bson import ObjectId
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, UserRole
from app.schemas.web_notification import WebNotificationType
from app.services.web_notification import WebNotificationService
from app.schemas.report import (
    ReportCreate,
    ReportDismiss,
    ReportListResponse,
    ReportResolve,
    ReportResponse,
    ReportStatus,
)


class ReportService:
    @staticmethod
    async def create_report(
        reporter: User,
        payload: ReportCreate,
        db: AsyncSession,
        reports_collection: AsyncCollection,
    ) -> ReportResponse:
        # Reporter cannot report themselves
        if reporter.id == payload.reported_user_id:
            raise HTTPException(
                status_code=400,
                detail="You cannot report yourself",
            )

        # reported_user_id must exist in Postgres
        stmt = select(User).where(User.id == payload.reported_user_id)
        result = await db.execute(stmt)
        reported_user = result.scalar_one_or_none()
        if reported_user is None:
            raise HTTPException(
                status_code=404,
                detail="User not found",
            )

        # Reporter cannot report privileged users
        if reported_user.user_role != UserRole.client:
            raise HTTPException(
                status_code=400,
                detail="You cannot report a moderator/admin",
            )

        db_mongo = reports_collection.database
        activity = None
        message = None
        activity_oid = ObjectId(payload.activity_id) if payload.activity_id else None
        message_oid = (
            ObjectId(payload.chat_message_id) if payload.chat_message_id else None
        )

        if message_oid is not None:
            message = await db_mongo["chat_messages"].find_one({"_id": message_oid})
            if message is None:
                raise HTTPException(status_code=404, detail="Chat message not found")
            if int(message.get("user_id")) != payload.reported_user_id:
                raise HTTPException(
                    status_code=400,
                    detail="Chat message does not belong to reported user",
                )
            message_activity_id = message.get("activity_id")
            if activity_oid is not None and message_activity_id != activity_oid:
                raise HTTPException(
                    status_code=400,
                    detail="Chat message does not belong to the activity",
                )
            activity_oid = message_activity_id

        if activity_oid is not None:
            activity = await db_mongo["activities"].find_one({"_id": activity_oid})
            if activity is None:
                raise HTTPException(status_code=404, detail="Activity not found")

            membership_col = db_mongo["membership"]
            reporter_membership = await membership_col.find_one(
                {
                    "activity_id": activity_oid,
                    "user_id": reporter.id,
                    "status": "approved",
                }
            )
            if (
                activity.get("creator_id") != reporter.id
                and reporter_membership is None
            ):
                raise HTTPException(
                    status_code=403,
                    detail="You cannot report in an activity you do not participate in",
                )

            reported_membership = await membership_col.find_one(
                {
                    "activity_id": activity_oid,
                    "user_id": payload.reported_user_id,
                    "status": {"$in": ["approved", "left", "kicked"]},
                }
            )
            if (
                activity.get("creator_id") != payload.reported_user_id
                and reported_membership is None
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Reported user is not related to this activity",
                )

        # Prevent duplicate active reports
        dup_query = {
            "reporter_id": reporter.id,
            "reported_user_id": payload.reported_user_id,
            "status": {"$in": ["open", "in_review"]},
            "activity_id": activity_oid,
            "chat_message_id": message_oid,
        }
        existing = await reports_collection.find_one(dup_query)
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail="You have already reported this user in this context",
            )

        now = datetime.now(timezone.utc)
        report_doc = {
            "reporter_id": reporter.id,
            "reported_user_id": payload.reported_user_id,
            "activity_id": activity_oid,
            "chat_message_id": message_oid,
            "reason": payload.reason,
            "status": ReportStatus.open.value,
            "moderator_id": None,
            "moderator_notes": None,
            "resolution": None,
            "created_at": now,
            "updated_at": now,
            "taken_at": None,
            "resolved_at": None,
        }

        res = await reports_collection.insert_one(report_doc)
        report_doc["_id"] = res.inserted_id
        return ReportResponse(**report_doc)

    @staticmethod
    async def list_reports(
        moderator: User,
        status: ReportStatus | None,
        cursor: str | None,
        limit: int,
        reports_collection: AsyncCollection,
    ) -> ReportListResponse:
        query = {}
        if status is not None:
            query["status"] = status.value

        count_query = query.copy()

        if cursor is not None:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(
                    status_code=400,
                    detail="Invalid cursor",
                )
            query["_id"] = {"$lt": ObjectId(cursor)}

        limit = min(max(1, limit), 100)

        total = await reports_collection.count_documents(count_query)

        cursor_obj = reports_collection.find(query).sort("_id", -1).limit(limit + 1)
        reports = await cursor_obj.to_list(length=limit + 1)

        has_more = len(reports) > limit
        if has_more:
            items_docs = reports[:limit]
            next_cursor = str(items_docs[-1]["_id"])
        else:
            items_docs = reports
            next_cursor = None

        return ReportListResponse(
            items=[ReportResponse(**doc) for doc in items_docs],
            total=total,
            next_cursor=next_cursor,
            has_more=has_more,
        )

    @staticmethod
    async def take_report(
        report_id: str,
        moderator: User,
        reports_collection: AsyncCollection,
    ) -> ReportResponse:
        if not ObjectId.is_valid(report_id):
            raise HTTPException(
                status_code=400,
                detail="Invalid report id",
            )

        now = datetime.now(timezone.utc)
        report_oid = ObjectId(report_id)
        updated = await reports_collection.find_one_and_update(
            {"_id": report_oid, "status": ReportStatus.open.value},
            {
                "$set": {
                    "status": ReportStatus.in_review.value,
                    "moderator_id": moderator.id,
                    "taken_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

        if updated is None:
            existing = await reports_collection.find_one({"_id": report_oid})
            if existing is None:
                raise HTTPException(
                    status_code=404,
                    detail="Report not found",
                )
            raise HTTPException(
                status_code=400,
                detail="Only open reports can be taken",
            )

        return ReportResponse(**updated)

    @staticmethod
    async def resolve_report(
        report_id: str,
        moderator: User,
        payload: ReportResolve,
        db: AsyncSession,
        redis: Redis,
        reports_collection: AsyncCollection,
    ) -> ReportResponse:
        if not ObjectId.is_valid(report_id):
            raise HTTPException(
                status_code=400,
                detail="Invalid report id",
            )

        now = datetime.now(timezone.utc)
        report_oid = ObjectId(report_id)
        updated = await reports_collection.find_one_and_update(
            {
                "_id": report_oid,
                "status": ReportStatus.in_review.value,
                "moderator_id": moderator.id,
            },
            {
                "$set": {
                    "status": ReportStatus.resolved.value,
                    "resolution": payload.resolution,
                    "moderator_notes": payload.moderator_notes,
                    "resolved_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

        if updated is None:
            existing = await reports_collection.find_one({"_id": report_oid})
            if existing is None:
                raise HTTPException(
                    status_code=404,
                    detail="Report not found",
                )
            if existing.get("status") != ReportStatus.in_review.value:
                raise HTTPException(
                    status_code=400,
                    detail="Only reports in review can be resolved/dismissed",
                )
            raise HTTPException(
                status_code=403,
                detail="Only the assigned moderator can resolve/dismiss this report",
            )

        if payload.ban_user:
            from app.services.ban import BanService

            await BanService.ban_user(
                user_id=updated["reported_user_id"],
                moderator=moderator,
                reason=payload.ban_reason or payload.resolution,
                db=db,
                redis=redis,
                report_id=report_id,
                duration_days=payload.ban_duration_days,
            )

        notifications_col = reports_collection.database["notifications"]
        await WebNotificationService.create_notification(
            user_id=updated["reporter_id"],
            notification_type=WebNotificationType.report_resolved,
            title="Report resolved",
            body="Your report has been resolved.",
            data={"report_id": report_id, "status": "resolved"},
            collection=notifications_col,
            db=db,
        )

        return ReportResponse(**updated)

    @staticmethod
    async def dismiss_report(
        report_id: str,
        moderator: User,
        payload: ReportDismiss,
        db: AsyncSession,
        reports_collection: AsyncCollection,
    ) -> ReportResponse:
        if not ObjectId.is_valid(report_id):
            raise HTTPException(
                status_code=400,
                detail="Invalid report id",
            )

        now = datetime.now(timezone.utc)
        report_oid = ObjectId(report_id)
        updated = await reports_collection.find_one_and_update(
            {
                "_id": report_oid,
                "status": ReportStatus.in_review.value,
                "moderator_id": moderator.id,
            },
            {
                "$set": {
                    "status": ReportStatus.dismissed.value,
                    "resolution": payload.resolution,
                    "moderator_notes": payload.moderator_notes,
                    "resolved_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

        if updated is None:
            existing = await reports_collection.find_one({"_id": report_oid})
            if existing is None:
                raise HTTPException(
                    status_code=404,
                    detail="Report not found",
                )
            if existing.get("status") != ReportStatus.in_review.value:
                raise HTTPException(
                    status_code=400,
                    detail="Only reports in review can be resolved/dismissed",
                )
            raise HTTPException(
                status_code=403,
                detail="Only the assigned moderator can resolve/dismiss this report",
            )

        notifications_col = reports_collection.database["notifications"]
        await WebNotificationService.create_notification(
            user_id=updated["reporter_id"],
            notification_type=WebNotificationType.report_dismissed,
            title="Report dismissed",
            body="Your report has been dismissed.",
            data={"report_id": report_id, "status": "dismissed"},
            collection=notifications_col,
            db=db,
        )

        return ReportResponse(**updated)

    @staticmethod
    async def get_user_reports(
        user_id: int,
        moderator: User,
        cursor: str | None,
        limit: int,
        db: AsyncSession,
        reports_collection: AsyncCollection,
    ) -> ReportListResponse:
        # user_id must exist in Postgres
        stmt = select(User).where(User.id == user_id)
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if user is None:
            raise HTTPException(
                status_code=404,
                detail="User not found",
            )

        query = {"reported_user_id": user_id}
        count_query = query.copy()

        if cursor is not None:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(
                    status_code=400,
                    detail="Invalid cursor",
                )
            query["_id"] = {"$lt": ObjectId(cursor)}

        limit = min(max(1, limit), 100)

        total = await reports_collection.count_documents(count_query)

        cursor_obj = reports_collection.find(query).sort("_id", -1).limit(limit + 1)
        reports = await cursor_obj.to_list(length=limit + 1)

        has_more = len(reports) > limit
        if has_more:
            items_docs = reports[:limit]
            next_cursor = str(items_docs[-1]["_id"])
        else:
            items_docs = reports
            next_cursor = None

        return ReportListResponse(
            items=[ReportResponse(**doc) for doc in items_docs],
            total=total,
            next_cursor=next_cursor,
            has_more=has_more,
        )
