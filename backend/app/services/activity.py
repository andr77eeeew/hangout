from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException, status
from pymongo.asynchronous.collection import AsyncCollection, ReturnDocument
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.image_utils import build_image_url, normalize_image_key
from app.models.user import User, UserRole
from app.schemas.activity import (
    ActivityCategory,
    ActivityCreate,
    ActivityFormat,
    ActivityResponse,
    ActivityResponseFeed,
    ActivityStatus,
    ActivityUpdate,
    CoverStatus,
)
from app.schemas.web_notification import WebNotificationType
from app.services.activity_conflict import ActivityConflictService
from app.services.web_notification import WebNotificationService
from app.services.tag import TagService


class ActivityService:
    DEFAULT_ACTIVITY_DURATION = timedelta(hours=2)
    READ_ONLY_STATUSES = {
        ActivityStatus.ended.value,
        ActivityStatus.archived.value,
        ActivityStatus.canceled.value,
    }
    STARTED_ALLOWED_UPDATE_FIELDS = {"title", "description"}

    @staticmethod
    def _coerce_datetime(value):
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value

    @staticmethod
    def _normalize_activity_doc(doc: dict) -> dict:
        normalized = dict(doc)
        start_date = ActivityService._coerce_datetime(normalized.get("date"))
        if start_date is not None:
            normalized["date"] = start_date
        if normalized.get("end_date") is None and start_date is not None:
            normalized["end_date"] = (
                start_date + ActivityService.DEFAULT_ACTIVITY_DURATION
            )
        elif normalized.get("end_date") is not None:
            normalized["end_date"] = ActivityService._coerce_datetime(
                normalized["end_date"]
            )
        return normalized

    @staticmethod
    async def _get_activity_doc_or_404(
        activity_id: str, collection: AsyncCollection
    ) -> dict:
        if not ObjectId.is_valid(activity_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid activity id"
            )
        doc = await collection.find_one({"_id": ObjectId(activity_id)})
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Activity not found"
            )
        return doc

    @staticmethod
    def _check_manage_permission(activity_doc, current_user) -> None:
        if (
            not activity_doc["creator_id"] == current_user.id
            and not current_user.user_role == UserRole.moderator
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to this activity",
            )

    @staticmethod
    async def _fetch_users_map(user_ids: set[int], db: AsyncSession) -> dict[int, User]:
        """
        Loads users in a single batch request.
        Always pass all required IDs at once, do not call in a loop!
        """
        if not user_ids:
            return {}

        result = await db.execute(
            select(User).where(
                User.id.in_(user_ids),
                User.is_active.is_(True),
            )
        )
        users = result.scalars().all()
        return {user.id: user for user in users}

    @staticmethod
    def _build_creator_preview(user: User | None, s3_public_sign) -> dict | None:
        if user is None:
            return None

        return {
            "id": user.id,
            "username": user.username,
            "avatar_key": normalize_image_key(user.avatar),
            "avatar_url": build_image_url(user.avatar, s3_public_sign),
        }

    @staticmethod
    async def _to_activity_response(
        doc: dict, db: AsyncSession, s3_public_sign
    ) -> ActivityResponse:
        users_map = await ActivityService._fetch_users_map({doc["creator_id"]}, db)
        creator = ActivityService._build_creator_preview(
            users_map.get(doc["creator_id"]), s3_public_sign
        )

        ActivityService._enrich_cover_url(doc, s3_public_sign)

        return ActivityResponse(
            **ActivityService._normalize_activity_doc(doc), creator=creator
        )

    @staticmethod
    def _enrich_cover_url(doc: dict, s3_public_sign) -> None:
        if doc.get("category") != ActivityCategory.games.value:
            return
        extra = doc.get("extra_data", {})
        if extra.get("cover_status") == CoverStatus.ready.value and extra.get(
            "cover_key"
        ):
            extra["cover_url"] = build_image_url(extra["cover_key"], s3_public_sign)
        else:
            extra["cover_url"] = None

    @staticmethod
    async def _build_activity_items(
        docs: list[dict], db: AsyncSession, s3_public_sign
    ) -> list[ActivityResponse]:
        creator_ids = {doc["creator_id"] for doc in docs}
        users_map = await ActivityService._fetch_users_map(creator_ids, db)

        items: list[ActivityResponse] = []
        for doc in docs:
            doc = ActivityService._normalize_activity_doc(doc)
            ActivityService._enrich_cover_url(doc, s3_public_sign)
            creator = ActivityService._build_creator_preview(
                users_map.get(doc["creator_id"]), s3_public_sign
            )
            items.append(ActivityResponse(**doc, creator=creator))
        return items

    @staticmethod
    async def list_created_activities(
        creator_id: int,
        collection: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ActivityResponseFeed:
        query: dict = {"creator_id": creator_id}

        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            query["_id"] = {"$lt": ObjectId(cursor)}

        limit = max(1, min(limit, 100))

        docs = await (
            collection.find(query)
            .sort("_id", -1)
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )

        has_more = len(docs) > limit
        items_docs = docs[:limit]
        next_cursor = str(items_docs[-1]["_id"]) if has_more and items_docs else None

        items = await ActivityService._build_activity_items(
            items_docs, db, s3_public_sign
        )
        return ActivityResponseFeed(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def list_joined_activities(
        user_id: int,
        membership_col: AsyncCollection,
        activities_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ActivityResponseFeed:
        membership_query: dict = {"user_id": user_id, "status": "approved"}

        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            membership_query["_id"] = {"$lt": ObjectId(cursor)}

        limit = max(1, min(limit, 100))

        memberships = await (
            membership_col.find(membership_query)
            .sort("_id", -1)
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )

        has_more = len(memberships) > limit
        page_memberships = memberships[:limit]
        next_cursor = (
            str(page_memberships[-1]["_id"]) if has_more and page_memberships else None
        )

        activity_ids = [m["activity_id"] for m in page_memberships]
        if not activity_ids:
            return ActivityResponseFeed(
                items=[], next_cursor=next_cursor, has_more=has_more
            )

        docs = await activities_col.find({"_id": {"$in": activity_ids}}).to_list(
            length=len(activity_ids)
        )
        docs_map = {doc["_id"]: doc for doc in docs}
        ordered_docs = [
            docs_map[activity_id]
            for activity_id in activity_ids
            if activity_id in docs_map
        ]

        items = await ActivityService._build_activity_items(
            ordered_docs, db, s3_public_sign
        )
        return ActivityResponseFeed(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def create_activity(
        activity_data: ActivityCreate,
        creator_id: int,
        collection: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
    ) -> ActivityResponse:
        now = datetime.now(timezone.utc)

        await TagService.get_or_create_tags(db, activity_data.tags)

        activity_dict = activity_data.model_dump()
        if activity_dict.get("end_date") is None:
            activity_dict["end_date"] = (
                activity_dict["date"] + ActivityService.DEFAULT_ACTIVITY_DURATION
            )
        activity_dict["creator_id"] = creator_id
        activity_dict["current_members"] = 1
        activity_dict["status"] = ActivityStatus.active.value
        activity_dict["created_at"] = now
        activity_dict["updated_at"] = now

        await ActivityConflictService.ensure_user_available(
            user_id=creator_id,
            start_date=activity_dict["date"],
            end_date=activity_dict.get("end_date"),
            activity_format=activity_dict["format"],
            activities_col=collection,
            membership_col=membership_col,
        )

        if activity_dict.get("category") == ActivityCategory.games.value:
            if "extra_data" in activity_dict:
                activity_dict["extra_data"]["cover_status"] = CoverStatus.pending.value

        result = await collection.insert_one(activity_dict)

        # Auto-join: creator becomes the first member
        await membership_col.insert_one(
            {
                "activity_id": result.inserted_id,
                "user_id": creator_id,
                "status": "approved",
                "joined_at": now,
            }
        )

        await db.execute(
            update(User)
            .where(User.id == creator_id)
            .values(created_activities_count=User.created_activities_count + 1)
        )
        await db.commit()

        if activity_dict.get("category") == ActivityCategory.games.value:
            extra = activity_dict.get("extra_data", {})
            game_name = extra.get("game_name")
            if game_name:
                from app.tasks.rawg import fetch_game_cover

                fetch_game_cover.delay(str(result.inserted_id), game_name)

        if activity_dict.get("tags"):
            from app.tasks.web_notifications import notify_tag_matching_users

            notify_tag_matching_users.delay(str(result.inserted_id))

        # `insert_one` mutates `activity_dict` to set `_id`; the document
        # is already in memory, no need to re-fetch from Mongo.
        return await ActivityService._to_activity_response(
            activity_dict, db, s3_public_sign
        )

    @staticmethod
    async def list_feed(
        collection: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        limit: int = 10,
        cursor: str | None = None,
        category: ActivityCategory | None = None,
        format: ActivityFormat | None = None,
        tags: list[str] | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> ActivityResponseFeed:
        query: dict = {"status": ActivityStatus.active.value}

        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            query["_id"] = {"$lt": ObjectId(cursor)}

        if category:
            query["category"] = category.value

        if format:
            query["format"] = format.value

        if tags:
            query["tags"] = {"$all": tags}

        if date_from or date_to:
            date_filter: dict = {}
            if date_from:
                date_filter["$gte"] = date_from
            if date_to:
                date_filter["$lte"] = date_to
            query["date"] = date_filter
        limit = max(1, min(limit, 50))

        docs = await (
            collection.find(query)
            .sort("_id", -1)
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )

        has_more = len(docs) > limit
        items_docs = docs[:limit]
        next_cursor = str(items_docs[-1]["_id"]) if has_more and items_docs else None

        items = await ActivityService._build_activity_items(
            items_docs, db, s3_public_sign
        )

        return ActivityResponseFeed(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def get_activity(
        activity_id: str, collection: AsyncCollection, db: AsyncSession, s3_public_sign
    ) -> ActivityResponse:
        doc = await ActivityService._get_activity_doc_or_404(activity_id, collection)

        return await ActivityService._to_activity_response(doc, db, s3_public_sign)

    @staticmethod
    async def update_activity(
        activity_id: str,
        data: ActivityUpdate,
        current_user: User,
        collection: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
    ) -> ActivityResponse:
        doc = await ActivityService._get_activity_doc_or_404(activity_id, collection)

        ActivityService._check_manage_permission(doc, current_user)

        update_data = data.model_dump(exclude_unset=True)

        if not update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Nothing to update"
            )

        current_status = doc.get("status")
        if current_status in ActivityService.READ_ONLY_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Activity can no longer be edited",
            )
        if current_status == ActivityStatus.started.value:
            disallowed = (
                set(update_data) - ActivityService.STARTED_ALLOWED_UPDATE_FIELDS
            )
            if disallowed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Started activity allows only title and description updates",
                )

        if "max_members" in update_data and update_data["max_members"] < doc.get(
            "current_members", 1
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="max_members cannot be lower than current_members",
            )

        added_tags: set[str] = set()
        if "tags" in update_data:
            await TagService.get_or_create_tags(db, update_data["tags"])
            old_tags = set(doc.get("tags") or [])
            new_tags = set(update_data["tags"] or [])
            added_tags = new_tags - old_tags

        old_game_name = None
        if doc.get("category") == ActivityCategory.games.value:
            old_game_name = (doc.get("extra_data") or {}).get("game_name")

        # Validate the merged final document (stored doc + payload changes)
        merged = {**doc, **update_data}

        # Normalize types for comparison (handling potential Enum objects)
        fmt = merged.get("format")
        if fmt is not None and hasattr(fmt, "value"):
            fmt = fmt.value

        cat = merged.get("category")
        if cat is not None and hasattr(cat, "value"):
            cat = cat.value

        loc = merged.get("location")
        extra = merged.get("extra_data")

        # 1. Offline format requires location
        if fmt == "offline" and loc is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="location is required for offline activity",
            )

        start_date = ActivityService._coerce_datetime(merged.get("date"))
        end_date = ActivityService._coerce_datetime(merged.get("end_date"))
        if start_date is not None and end_date is None:
            end_date = start_date + ActivityService.DEFAULT_ACTIVITY_DURATION
            update_data.setdefault("end_date", end_date)
        if start_date is not None and end_date is not None and end_date <= start_date:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="end_date must be after date",
            )

        # Enforce the same 2-hour-future policy that create uses, but only
        # when the time window is part of the change (otherwise legitimate
        # title/description edits within the window would be blocked).
        if {"date", "end_date", "format"}.intersection(update_data) and start_date is not None:
            if start_date.tzinfo is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="date must include timezone",
                )
            start_utc = start_date.astimezone(timezone.utc)
            now_utc = datetime.now(timezone.utc)
            if start_utc - now_utc < timedelta(hours=2):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Activity must be scheduled at least 2 hours in advance",
                )

        # 2. Category vs extra_data sync
        if cat == "foods":
            if extra is not None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="For 'foods' category, extra_data must be null",
                )
        else:
            if extra is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"extra_data is required for {cat} category",
                )

            # extra can be a dictionary or a Pydantic model
            extra_cat = (
                extra.get("category")
                if isinstance(extra, dict)
                else getattr(extra, "category", None)
            )
            if extra_cat is not None and hasattr(extra_cat, "value"):
                extra_cat = extra_cat.value

            if extra_cat != cat:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Activity category must match extra_data category",
                )

        if {"date", "end_date", "format"}.intersection(update_data):
            participant_memberships = await membership_col.find(
                {
                    "activity_id": ObjectId(activity_id),
                    "status": "approved",
                },
                {"user_id": 1},
            ).to_list(length=1000)
            participant_ids = [m["user_id"] for m in participant_memberships]
            user_ids_to_check = [doc["creator_id"], *participant_ids]
            await ActivityConflictService.ensure_users_available(
                user_ids=user_ids_to_check,
                start_date=start_date,
                end_date=end_date,
                activity_format=fmt,
                activities_col=collection,
                membership_col=membership_col,
                exclude_activity_id=ObjectId(activity_id),
            )

        new_game_name = None
        if cat == ActivityCategory.games.value or cat == "games":
            new_extra = update_data.get("extra_data", merged.get("extra_data") or {})
            if not isinstance(new_extra, dict):
                new_extra = new_extra.model_dump()
            new_game_name = new_extra.get("game_name")
            if new_game_name and new_game_name != old_game_name:
                new_extra = dict(new_extra)
                new_extra.update(
                    {
                        "cover_key": None,
                        "cover_url": None,
                        "cover_status": CoverStatus.pending.value,
                        "game_id": None,
                    }
                )
                update_data["extra_data"] = new_extra

        update_data["updated_at"] = datetime.now(timezone.utc)

        result = await collection.find_one_and_update(
            {"_id": ObjectId(activity_id)},
            {"$set": update_data},
            return_document=ReturnDocument.AFTER,
        )
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Activity not found after update",
            )

        if new_game_name:
            from app.tasks.rawg import fetch_game_cover

            fetch_game_cover.delay(str(result["_id"]), new_game_name)

        # Notify subscribers of newly added tags (mirrors create_activity).
        if "tags" in update_data and added_tags:
            from app.tasks.web_notifications import notify_tag_matching_users

            notify_tag_matching_users.delay(str(result["_id"]))

        return await ActivityService._to_activity_response(result, db, s3_public_sign)

    @staticmethod
    async def delete_activity(
        activity_id: str,
        current_user: User,
        collection: AsyncCollection,
        membership_col: AsyncCollection | None = None,
        notifications_col: AsyncCollection | None = None,
        db: AsyncSession | None = None,
    ) -> None:
        doc = await ActivityService._get_activity_doc_or_404(activity_id, collection)
        ActivityService._check_manage_permission(doc, current_user)

        current_status = doc.get("status")
        if current_status == ActivityStatus.canceled.value:
            return
        if current_status in {
            ActivityStatus.ended.value,
            ActivityStatus.archived.value,
        }:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Ended or archived activity cannot be canceled",
            )

        now = datetime.now(timezone.utc)
        result = await collection.update_one(
            {
                "_id": ObjectId(activity_id),
                "status": {"$ne": ActivityStatus.canceled.value},
            },
            {
                "$set": {
                    "status": ActivityStatus.canceled.value,
                    "canceled_at": now,
                    "updated_at": now,
                }
            },
        )

        if result.matched_count == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

        # Decrement creator's created_activities_count so public profile
        # counters stop drifting upward as activities get canceled.
        if db is not None:
            await db.execute(
                update(User)
                .where(
                    User.id == doc["creator_id"],
                    User.created_activities_count > 0,
                )
                .values(
                    created_activities_count=User.created_activities_count - 1
                )
            )
            await db.commit()

        # Notify approved participants asynchronously, with redis-backed dedup
        # so retries / double-clicks do not produce duplicate alerts.
        from app.tasks.web_notifications import notify_activity_canceled_task

        notify_activity_canceled_task.delay(activity_id)
