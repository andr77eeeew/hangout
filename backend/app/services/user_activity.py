from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.collection import AsyncCollection
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.activity import ActivityResponseFeed, ActivityStatus
from app.schemas.user_activity import (
    ActivitySectionResponse,
    MyActivitiesResponse,
    MyActivitySection,
)
from app.services.activity import ActivityService


class UserActivityService:
    SECTION_STATUSES = {
        MyActivitySection.created: [
            ActivityStatus.active.value,
            ActivityStatus.started.value,
            ActivityStatus.ended.value,
        ],
        MyActivitySection.participating: [ActivityStatus.active.value],
        MyActivitySection.started: [ActivityStatus.started.value],
        MyActivitySection.ended: [ActivityStatus.ended.value],
        MyActivitySection.archived: [ActivityStatus.archived.value],
    }

    @staticmethod
    def _empty_section() -> ActivitySectionResponse:
        return ActivitySectionResponse(items=[], next_cursor=None, has_more=False)

    @staticmethod
    async def _get_user_activity_ids(
        user_id: int,
        membership_col: AsyncCollection,
        *,
        limit: int,
    ) -> list[ObjectId]:
        memberships = await (
            membership_col.find({"user_id": user_id, "status": "approved"})
            .sort("_id", -1)
            .limit(limit)
            .to_list(length=limit)
        )
        return [m["activity_id"] for m in memberships]

    @staticmethod
    async def list_section(
        *,
        user_id: int,
        section: MyActivitySection,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ActivitySectionResponse:
        limit = max(1, min(limit, 100))
        query: dict = {}

        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            query["_id"] = {"$lt": ObjectId(cursor)}

        statuses = UserActivityService.SECTION_STATUSES[section]
        query["status"] = statuses[0] if len(statuses) == 1 else {"$in": statuses}

        if section in {MyActivitySection.created, MyActivitySection.archived}:
            query["creator_id"] = user_id
        else:
            activity_ids = await UserActivityService._get_user_activity_ids(
                user_id, membership_col, limit=1000
            )
            if not activity_ids:
                return UserActivityService._empty_section()
            query["_id"] = {"$in": activity_ids, **query.get("_id", {})}
            query["creator_id"] = {"$ne": user_id}

        docs = await (
            activities_col.find(query)
            .sort("_id", -1)
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )
        has_more = len(docs) > limit
        page_docs = docs[:limit]
        next_cursor = str(page_docs[-1]["_id"]) if has_more and page_docs else None
        items = await ActivityService._build_activity_items(
            page_docs, db, s3_public_sign
        )
        return ActivitySectionResponse(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def list_my_activities(
        *,
        user_id: int,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        section: MyActivitySection | None = None,
        limit: int = 20,
        cursor: str | None = None,
        limit_per_section: int = 10,
    ) -> MyActivitiesResponse | ActivityResponseFeed:
        if section is not None:
            return await UserActivityService.list_section(
                user_id=user_id,
                section=section,
                activities_col=activities_col,
                membership_col=membership_col,
                db=db,
                s3_public_sign=s3_public_sign,
                limit=limit,
                cursor=cursor,
            )

        sections = {}
        for section_name in MyActivitySection:
            sections[section_name.value] = await UserActivityService.list_section(
                user_id=user_id,
                section=section_name,
                activities_col=activities_col,
                membership_col=membership_col,
                db=db,
                s3_public_sign=s3_public_sign,
                limit=limit_per_section,
            )
        return MyActivitiesResponse(**sections)
