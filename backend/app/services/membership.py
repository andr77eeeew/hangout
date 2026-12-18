from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException, status
from pymongo.asynchronous.collection import AsyncCollection, ReturnDocument
from pymongo.errors import DuplicateKeyError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.image_utils import build_image_url
from app.core.ws_manager import connection_manager
from app.models.user import User
from app.services.activity_conflict import ActivityConflictService
from app.schemas.membership import (
    MemberPreview,
    MembershipListResponse,
    MembershipResponse,
    MembershipStatus,
    PendingMembershipFeed,
    PendingMembershipItem,
)


async def _decrement_visited_if_attended(
    *,
    membership: dict,
    db: AsyncSession | None,
) -> None:
    """If membership was already counted as attended, roll back the +1."""
    if db is None:
        return
    if membership.get("attended_at") is None:
        return
    await db.execute(
        update(User)
        .where(
            User.id == int(membership["user_id"]),
            User.visited_activities_count > 0,
        )
        .values(visited_activities_count=User.visited_activities_count - 1)
    )
    await db.commit()


class MembershipService:
    @staticmethod
    async def _get_active_activity_or_400(
        activity_id: str,
        activities_col: AsyncCollection,
    ) -> dict:
        if not ObjectId.is_valid(activity_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid activity id"
            )
        doc = await activities_col.find_one({"_id": ObjectId(activity_id)})
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Activity not found"
            )
        if doc["status"] != "active":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Activity is not active",
            )
        return doc

    @staticmethod
    async def join_activity(
        user_id: int,
        activity_id: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        notifications_col: AsyncCollection | None = None,
        db: AsyncSession | None = None,
    ) -> MembershipResponse:
        activity = await MembershipService._get_active_activity_or_400(
            activity_id, activities_col
        )

        if activity["creator_id"] == user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot join own activity",
            )

        if activity["current_members"] >= activity["max_members"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Activity is full",
            )

        await ActivityConflictService.ensure_user_available(
            user_id=user_id,
            start_date=activity["date"],
            end_date=activity.get("end_date"),
            activity_format=activity["format"],
            activities_col=activities_col,
            membership_col=membership_col,
            exclude_activity_id=activity["_id"],
        )

        if activity["type"] == "open":
            membership_status = MembershipStatus.approved
        else:
            membership_status = MembershipStatus.pending

        now = datetime.now(timezone.utc)

        # For open activities reserve the seat ATOMICALLY before creating the
        # membership doc. This avoids orphaned approved memberships when the
        # process crashes between insert_one and the capacity check.
        if membership_status == MembershipStatus.approved:
            reserved = await activities_col.find_one_and_update(
                {
                    "_id": ObjectId(activity_id),
                    "current_members": {"$lt": activity["max_members"]},
                },
                {"$inc": {"current_members": 1}},
            )
            if reserved is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Activity is full",
                )

        membership_doc = {
            "activity_id": ObjectId(activity_id),
            "user_id": user_id,
            "status": membership_status.value,
            "joined_at": now,
        }

        try:
            result = await membership_col.insert_one(membership_doc)
        except DuplicateKeyError:
            if membership_status == MembershipStatus.approved:
                # Roll back the seat we reserved before raising.
                await activities_col.update_one(
                    {
                        "_id": ObjectId(activity_id),
                        "current_members": {"$gt": 0},
                    },
                    {"$inc": {"current_members": -1}},
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Already applied to this activity",
            )

        created = await membership_col.find_one({"_id": result.inserted_id})
        assert created is not None
        if activity["type"] == "closed":
            from app.tasks.web_notifications import notify_membership_change_task

            notify_membership_change_task.delay(
                recipient_user_id=activity["creator_id"],
                activity_id=str(activity["_id"]),
                membership_id=str(created["_id"]),
                change_type="applied",
                actor_user_id=user_id,
            )
        return MembershipResponse(**created, user_preview=None)

    @staticmethod
    async def _get_membership_or_404(
        membership_id: str,
        membership_col: AsyncCollection,
    ) -> dict:
        if not ObjectId.is_valid(membership_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid membership id",
            )
        doc = await membership_col.find_one({"_id": ObjectId(membership_id)})
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Membership not found",
            )
        return doc

    @staticmethod
    async def _check_creator_or_moderator(
        activity_id: ObjectId,
        user_id: int,
        is_moderator: bool,
        activities_col: AsyncCollection,
    ) -> dict:
        """Fetch activity and verify the user is its creator or a moderator."""
        activity = await activities_col.find_one({"_id": activity_id})
        if activity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Activity not found",
            )
        if activity["creator_id"] != user_id and not is_moderator:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the activity creator can manage members",
            )
        return activity

    @staticmethod
    async def approve_member(
        user_id: int,
        is_moderator: bool,
        membership_id: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        expected_activity_id: str | None = None,
        notifications_col: AsyncCollection | None = None,
        db: AsyncSession | None = None,
    ) -> MembershipResponse:
        membership = await MembershipService._get_membership_or_404(
            membership_id, membership_col
        )
        if expected_activity_id is not None:
            if not ObjectId.is_valid(expected_activity_id) or membership[
                "activity_id"
            ] != ObjectId(expected_activity_id):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found"
                )

        activity = await MembershipService._check_creator_or_moderator(
            membership["activity_id"], user_id, is_moderator, activities_col
        )

        if membership["status"] != MembershipStatus.pending.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only pending memberships can be approved",
            )

        await ActivityConflictService.ensure_user_available(
            user_id=membership["user_id"],
            start_date=activity["date"],
            end_date=activity.get("end_date"),
            activity_format=activity["format"],
            activities_col=activities_col,
            membership_col=membership_col,
            exclude_activity_id=activity["_id"],
        )

        updated = await membership_col.find_one_and_update(
            {
                "_id": membership["_id"],
                "status": MembershipStatus.pending.value,
            },
            {"$set": {"status": MembershipStatus.approved.value}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only pending memberships can be approved",
            )

        updated_activity = await activities_col.find_one_and_update(
            {
                "_id": membership["activity_id"],
                "current_members": {"$lt": activity["max_members"]},
            },
            {"$inc": {"current_members": 1}},
        )
        if updated_activity is None:
            await membership_col.update_one(
                {"_id": membership["_id"], "status": MembershipStatus.approved.value},
                {"$set": {"status": MembershipStatus.pending.value}},
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Activity is full",
            )
        from app.tasks.web_notifications import notify_membership_change_task

        notify_membership_change_task.delay(
            recipient_user_id=membership["user_id"],
            activity_id=str(activity["_id"]),
            membership_id=str(updated["_id"]),
            change_type="approved",
        )
        return MembershipResponse(**updated, user_preview=None)

    @staticmethod
    async def reject_member(
        user_id: int,
        is_moderator: bool,
        membership_id: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        expected_activity_id: str | None = None,
        notifications_col: AsyncCollection | None = None,
        db: AsyncSession | None = None,
    ) -> MembershipResponse:
        membership = await MembershipService._get_membership_or_404(
            membership_id, membership_col
        )
        if expected_activity_id is not None:
            if not ObjectId.is_valid(expected_activity_id) or membership[
                "activity_id"
            ] != ObjectId(expected_activity_id):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found"
                )

        activity = await MembershipService._check_creator_or_moderator(
            membership["activity_id"], user_id, is_moderator, activities_col
        )

        if membership["status"] != MembershipStatus.pending.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only pending memberships can be rejected",
            )

        updated = await membership_col.find_one_and_update(
            {
                "_id": membership["_id"],
                "status": MembershipStatus.pending.value,
            },
            {"$set": {"status": MembershipStatus.rejected.value}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only pending memberships can be rejected",
            )
        from app.tasks.web_notifications import notify_membership_change_task

        notify_membership_change_task.delay(
            recipient_user_id=membership["user_id"],
            activity_id=str(activity["_id"]),
            membership_id=str(updated["_id"]),
            change_type="rejected",
        )
        return MembershipResponse(**updated, user_preview=None)

    @staticmethod
    async def kick_member(
        user_id: int,
        is_moderator: bool,
        membership_id: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        expected_activity_id: str | None = None,
        notifications_col: AsyncCollection | None = None,
        db: AsyncSession | None = None,
    ) -> MembershipResponse:
        membership = await MembershipService._get_membership_or_404(
            membership_id, membership_col
        )
        if expected_activity_id is not None:
            if not ObjectId.is_valid(expected_activity_id) or membership[
                "activity_id"
            ] != ObjectId(expected_activity_id):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Membership not found"
                )

        activity = await MembershipService._check_creator_or_moderator(
            membership["activity_id"], user_id, is_moderator, activities_col
        )

        if membership["status"] != MembershipStatus.approved.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only approved members can be kicked",
            )

        # Prevent kicking the creator (they have a membership record too)
        if membership["user_id"] == user_id and not is_moderator:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot kick yourself",
            )

        updated = await membership_col.find_one_and_update(
            {
                "_id": membership["_id"],
                "status": MembershipStatus.approved.value,
            },
            {"$set": {"status": MembershipStatus.kicked.value}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only approved members can be kicked",
            )

        await activities_col.find_one_and_update(
            {
                "_id": membership["activity_id"],
                "current_members": {"$gt": 1},
            },
            {"$inc": {"current_members": -1}},
        )

        await _decrement_visited_if_attended(membership=membership, db=db)

        # Drop active chat WS so kicked user stops receiving messages immediately.
        await connection_manager.disconnect_user(
            activity_id=str(activity["_id"]),
            user_id=int(membership["user_id"]),
            code=4003,
            reason="Kicked from activity",
        )

        from app.tasks.web_notifications import notify_membership_change_task

        notify_membership_change_task.delay(
            recipient_user_id=membership["user_id"],
            activity_id=str(activity["_id"]),
            membership_id=str(updated["_id"]),
            change_type="kicked",
        )
        return MembershipResponse(**updated, user_preview=None)

    @staticmethod
    async def leave_activity(
        user_id: int,
        activity_id: str,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession | None = None,
    ) -> None:
        if not ObjectId.is_valid(activity_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid activity id",
            )

        # Creator cannot leave their own activity
        activity = await activities_col.find_one({"_id": ObjectId(activity_id)})
        if activity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Activity not found",
            )
        if activity["creator_id"] == user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Creator cannot leave own activity",
            )

        membership = await membership_col.find_one(
            {
                "activity_id": ObjectId(activity_id),
                "user_id": user_id,
                "status": MembershipStatus.approved.value,
            }
        )
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Active membership not found",
            )

        update_result = await membership_col.update_one(
            {
                "_id": membership["_id"],
                "status": MembershipStatus.approved.value,
            },
            {"$set": {"status": MembershipStatus.left.value}},
        )
        modified_count = getattr(update_result, "modified_count", None)
        if isinstance(modified_count, int) and modified_count == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Active membership not found",
            )

        await activities_col.find_one_and_update(
            {
                "_id": ObjectId(activity_id),
                "current_members": {"$gt": 1},
            },
            {"$inc": {"current_members": -1}},
        )

        await _decrement_visited_if_attended(membership=membership, db=db)

    @staticmethod
    async def list_members(
        activity_id: str,
        current_user_id: int,
        is_moderator: bool,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
    ) -> MembershipListResponse:
        if not ObjectId.is_valid(activity_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid activity id",
            )

        activity = await activities_col.find_one({"_id": ObjectId(activity_id)})
        if activity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Activity not found",
            )

        is_creator_or_mod = (activity["creator_id"] == current_user_id) or is_moderator

        if is_creator_or_mod:
            allowed_statuses = [
                MembershipStatus.approved.value,
                MembershipStatus.pending.value,
            ]
        else:
            allowed_statuses = [MembershipStatus.approved.value]

        cursor = membership_col.find(
            {
                "activity_id": ObjectId(activity_id),
                "status": {"$in": allowed_statuses},
            }
        )
        memberships = await cursor.to_list(length=100)

        user_ids = {m["user_id"] for m in memberships}
        users_map = {}
        if user_ids:
            result = await db.execute(
                select(User).where(
                    User.id.in_(user_ids),
                    User.is_active.is_(True),
                )
            )
            users = result.scalars().all()
            users_map = {user.id: user for user in users}

        items = []
        for m in memberships:
            user = users_map.get(m["user_id"])
            preview = None
            if user:
                preview = MemberPreview(
                    id=user.id,
                    username=user.username,
                    avatar_url=build_image_url(user.avatar, s3_public_sign)
                    if user.avatar
                    else None,
                )

            items.append(
                MembershipResponse(
                    **m,
                    user_preview=preview,
                )
            )

        return MembershipListResponse(items=items, total=len(items))

    @staticmethod
    async def list_pending_for_creator(
        creator_id: int,
        activities_col: AsyncCollection,
        membership_col: AsyncCollection,
        db: AsyncSession,
        s3_public_sign,
        limit: int = 50,
        cursor: str | None = None,
    ) -> PendingMembershipFeed:
        from app.services.activity import ActivityService

        limit = max(1, min(limit, 100))

        creator_activities = await activities_col.find(
            {"creator_id": creator_id}, {"_id": 1}
        ).to_list(length=1000)
        creator_activity_ids = [doc["_id"] for doc in creator_activities]
        if not creator_activity_ids:
            return PendingMembershipFeed(items=[], next_cursor=None, has_more=False)

        membership_query: dict = {
            "activity_id": {"$in": creator_activity_ids},
            "status": MembershipStatus.pending.value,
        }
        if cursor:
            if not ObjectId.is_valid(cursor):
                raise HTTPException(status_code=400, detail="Invalid cursor")
            membership_query["_id"] = {"$lt": ObjectId(cursor)}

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
        if not page_memberships:
            return PendingMembershipFeed(
                items=[], next_cursor=next_cursor, has_more=has_more
            )

        activity_ids = {m["activity_id"] for m in page_memberships}
        activity_docs = await activities_col.find(
            {"_id": {"$in": list(activity_ids)}}
        ).to_list(length=len(activity_ids))
        activities = await ActivityService._build_activity_items(
            activity_docs, db, s3_public_sign
        )
        activities_map = {activity.id: activity for activity in activities}

        user_ids = {m["user_id"] for m in page_memberships}
        users_map = await ActivityService._fetch_users_map(user_ids, db)

        items: list[PendingMembershipItem] = []
        for m in page_memberships:
            activity = activities_map.get(str(m["activity_id"]))
            if activity is None:
                continue
            user = users_map.get(m["user_id"])
            preview = None
            if user:
                preview = MemberPreview(
                    id=user.id,
                    username=user.username,
                    avatar_url=build_image_url(user.avatar, s3_public_sign)
                    if user.avatar
                    else None,
                )
            items.append(
                PendingMembershipItem(
                    activity=activity,
                    membership=MembershipResponse(**m, user_preview=preview),
                )
            )

        return PendingMembershipFeed(
            items=items, next_cursor=next_cursor, has_more=has_more
        )

    @staticmethod
    async def get_my_membership(
        user_id: int,
        activity_id: str,
        membership_col: AsyncCollection,
        include_inactive: bool = False,
    ) -> MembershipResponse | None:
        if not ObjectId.is_valid(activity_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid activity id",
            )

        query: dict = {
            "activity_id": ObjectId(activity_id),
            "user_id": user_id,
        }
        if not include_inactive:
            # Default: only "live" memberships are reported back. This matches
            # how every other consumer (chat access, joined-feed, kick/leave)
            # filters memberships and prevents UIs from treating left/kicked
            # users as still part of the activity.
            query["status"] = {
                "$in": [
                    MembershipStatus.approved.value,
                    MembershipStatus.pending.value,
                ]
            }

        doc = await membership_col.find_one(query)
        if doc is None:
            return None

        return MembershipResponse(**doc, user_preview=None)
