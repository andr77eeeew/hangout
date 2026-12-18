import inspect

from bson import ObjectId
from fastapi import HTTPException
from pymongo.asynchronous.collection import AsyncCollection

from app.schemas.activity import ActivityStatus
from app.schemas.chat import ChatMessageResponse
from app.schemas.user_chat import (
    MyChatSection,
    MyChatsResponse,
    UserChatItem,
    UserChatSectionResponse,
)


class UserChatService:
    SECTION_STATUSES = {
        MyChatSection.created: [
            ActivityStatus.active.value,
            ActivityStatus.started.value,
        ],
        MyChatSection.participating: [
            ActivityStatus.active.value,
            ActivityStatus.started.value,
        ],
        MyChatSection.ended: [ActivityStatus.ended.value],
        MyChatSection.archived: [ActivityStatus.archived.value],
    }

    @staticmethod
    def _empty_section() -> UserChatSectionResponse:
        return UserChatSectionResponse(items=[], next_cursor=None, has_more=False)

    @staticmethod
    def _membership_statuses_for_section(section: MyChatSection) -> list[str]:
        return ["approved"]

    @staticmethod
    async def _get_user_activity_ids(
        user_id: int,
        membership_col: AsyncCollection,
        *,
        section: MyChatSection,
        limit: int,
    ) -> list[ObjectId]:
        memberships = await (
            membership_col.find(
                {
                    "user_id": user_id,
                    "status": {
                        "$in": UserChatService._membership_statuses_for_section(section)
                    },
                }
            )
            .sort("_id", -1)
            .limit(limit)
            .to_list(length=limit)
        )
        return [m["activity_id"] for m in memberships]

    @staticmethod
    async def _get_last_messages(
        activity_ids: list[ObjectId],
        chat_col: AsyncCollection,
    ) -> dict[ObjectId, dict]:
        if not activity_ids:
            return {}
        pipeline = [
            {"$match": {"activity_id": {"$in": activity_ids}}},
            {"$sort": {"_id": -1}},
            {"$group": {"_id": "$activity_id", "last": {"$first": "$$ROOT"}}},
        ]
        cursor = chat_col.aggregate(pipeline)
        if inspect.isawaitable(cursor):
            cursor = await cursor
        rows = await cursor.to_list(length=len(activity_ids))
        return {row["_id"]: row["last"] for row in rows}

    @staticmethod
    async def list_section(
        *,
        user_id: int,
        section: MyChatSection,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        chat_col: AsyncCollection,
        limit: int = 20,
        cursor: str | None = None,
    ) -> UserChatSectionResponse:
        limit = max(1, min(limit, 100))
        query: dict = {}
        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            query["_id"] = {"$lt": ObjectId(cursor)}

        statuses = UserChatService.SECTION_STATUSES[section]
        query["status"] = statuses[0] if len(statuses) == 1 else {"$in": statuses}

        if section == MyChatSection.created:
            query["creator_id"] = user_id
        else:
            activity_ids = await UserChatService._get_user_activity_ids(
                user_id, membership_col, section=section, limit=1000
            )
            if not activity_ids:
                return UserChatService._empty_section()
            query["_id"] = {"$in": activity_ids, **query.get("_id", {})}
            if section == MyChatSection.participating:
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
        activity_ids = [doc["_id"] for doc in page_docs]
        last_messages = await UserChatService._get_last_messages(activity_ids, chat_col)

        items: list[UserChatItem] = []
        for doc in page_docs:
            last_message_doc = last_messages.get(doc["_id"])
            last_message = (
                ChatMessageResponse(**last_message_doc) if last_message_doc else None
            )
            items.append(
                UserChatItem(
                    activity_id=doc["_id"],
                    title=doc.get("title") or "Unnamed Activity",
                    status=doc.get("status"),
                    last_message=last_message,
                    last_message_at=last_message.created_at if last_message else None,
                    unread_count=0,
                )
            )
        return UserChatSectionResponse(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def list_my_chats(
        *,
        user_id: int,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        chat_col: AsyncCollection,
        section: MyChatSection | None = None,
        limit: int = 20,
        cursor: str | None = None,
        limit_per_section: int = 10,
    ) -> MyChatsResponse | UserChatSectionResponse:
        if section is not None:
            return await UserChatService.list_section(
                user_id=user_id,
                section=section,
                activities_col=activities_col,
                membership_col=membership_col,
                chat_col=chat_col,
                limit=limit,
                cursor=cursor,
            )

        sections = {}
        for section_name in MyChatSection:
            sections[section_name.value] = await UserChatService.list_section(
                user_id=user_id,
                section=section_name,
                activities_col=activities_col,
                membership_col=membership_col,
                chat_col=chat_col,
                limit=limit_per_section,
            )
        return MyChatsResponse(**sections)
