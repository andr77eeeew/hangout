import asyncio
import inspect
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException, status
from pymongo.asynchronous.collection import AsyncCollection

from app.schemas.activity import ActivityFormat, ActivityStatus
from app.schemas.membership import MembershipStatus


class ActivityConflictService:
    DEFAULT_DURATION = timedelta(hours=2)
    OFFLINE_MIN_GAP = timedelta(hours=1)
    CONFLICT_STATUSES = [ActivityStatus.active.value, ActivityStatus.started.value]
    MEMBERSHIP_CONFLICT_STATUSES = [
        MembershipStatus.approved.value,
        MembershipStatus.pending.value,
    ]

    @staticmethod
    def _coerce_datetime(value: Any) -> datetime:
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed
        raise ValueError("Invalid datetime value")

    @staticmethod
    def _normalize_end_date(start_date: datetime, end_date: Any | None) -> datetime:
        if end_date is None:
            return start_date + ActivityConflictService.DEFAULT_DURATION
        return ActivityConflictService._coerce_datetime(end_date)

    @staticmethod
    def _format_value(value: Any) -> str:
        if hasattr(value, "value"):
            return value.value
        return str(value)

    @staticmethod
    def intervals_conflict(
        *,
        existing_start: datetime,
        existing_end: datetime,
        existing_format: str,
        new_start: datetime,
        new_end: datetime,
        new_format: str,
    ) -> bool:
        if existing_start < new_end and new_start < existing_end:
            return True

        minimum_gap = (
            ActivityConflictService.OFFLINE_MIN_GAP
            if existing_format == ActivityFormat.offline.value
            or new_format == ActivityFormat.offline.value
            else timedelta(0)
        )
        if minimum_gap == timedelta(0):
            return False

        if existing_end <= new_start:
            gap = new_start - existing_end
        else:
            gap = existing_start - new_end
        return gap < minimum_gap

    @staticmethod
    async def find_user_time_conflict(
        *,
        user_id: int,
        start_date: datetime,
        end_date: datetime | None,
        activity_format: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        exclude_activity_id: ObjectId | None = None,
    ) -> dict | None:
        new_start = ActivityConflictService._coerce_datetime(start_date)
        new_end = ActivityConflictService._normalize_end_date(new_start, end_date)
        new_format = ActivityConflictService._format_value(activity_format)

        membership_cursor = membership_col.find(
            {
                "user_id": user_id,
                "status": {"$in": ActivityConflictService.MEMBERSHIP_CONFLICT_STATUSES},
            },
            {"activity_id": 1},
        )
        if inspect.isawaitable(membership_cursor):
            membership_cursor = await membership_cursor
        memberships = await membership_cursor.to_list(length=1000)
        membership_activity_ids = [m["activity_id"] for m in memberships]

        candidate_query: dict[str, Any] = {
            "$or": [
                {"creator_id": user_id},
                {"_id": {"$in": membership_activity_ids}},
            ],
            "status": {"$in": ActivityConflictService.CONFLICT_STATUSES},
            "date": {"$lt": new_end + ActivityConflictService.OFFLINE_MIN_GAP},
        }
        if exclude_activity_id is not None:
            candidate_query["_id"] = {"$ne": exclude_activity_id}

        candidates_cursor = activities_col.find(candidate_query)
        if inspect.isawaitable(candidates_cursor):
            candidates_cursor = await candidates_cursor
        candidates = await candidates_cursor.to_list(length=1000)
        for candidate in candidates:
            existing_start = ActivityConflictService._coerce_datetime(candidate["date"])
            existing_end = ActivityConflictService._normalize_end_date(
                existing_start, candidate.get("end_date")
            )
            if existing_end <= new_start - ActivityConflictService.OFFLINE_MIN_GAP:
                continue
            existing_format = ActivityConflictService._format_value(
                candidate.get("format", ActivityFormat.online.value)
            )
            if ActivityConflictService.intervals_conflict(
                existing_start=existing_start,
                existing_end=existing_end,
                existing_format=existing_format,
                new_start=new_start,
                new_end=new_end,
                new_format=new_format,
            ):
                return candidate
        return None

    @staticmethod
    async def ensure_user_available(
        *,
        user_id: int,
        start_date: datetime,
        end_date: datetime | None,
        activity_format: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        exclude_activity_id: ObjectId | None = None,
    ) -> None:
        conflict = await ActivityConflictService.find_user_time_conflict(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
            activity_format=activity_format,
            activities_col=activities_col,
            membership_col=membership_col,
            exclude_activity_id=exclude_activity_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User already has an activity during this time",
            )

    @staticmethod
    async def ensure_users_available(
        *,
        user_ids: list[int],
        start_date: datetime,
        end_date: datetime | None,
        activity_format: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        exclude_activity_id: ObjectId | None = None,
    ) -> None:
        unique_ids = list(dict.fromkeys(user_ids))
        if not unique_ids:
            return
        # Run per-user conflict checks in parallel — each user does its own
        # Mongo round-trips and the checks are independent. With 20+ approved
        # members on an edited activity this turns N×RTT into a single RTT.
        await asyncio.gather(
            *[
                ActivityConflictService.ensure_user_available(
                    user_id=user_id,
                    start_date=start_date,
                    end_date=end_date,
                    activity_format=activity_format,
                    activities_col=activities_col,
                    membership_col=membership_col,
                    exclude_activity_id=exclude_activity_id,
                )
                for user_id in unique_ids
            ]
        )
