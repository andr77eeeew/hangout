from fastapi import APIRouter, Depends, Query, status
from pymongo.asynchronous.collection import AsyncCollection

from app.core.dependencies import get_current_user
from app.core.mongo import get_notifications_collection
from app.models.user import User
from app.schemas.web_notification import (
    MarkAllReadResponse,
    MarkReadResponse,
    UnreadCountResponse,
    WebNotificationFeed,
)
from app.services.web_notification import WebNotificationService

router = APIRouter(prefix="/user/notifications", tags=["Web Notifications"])


@router.get("", response_model=WebNotificationFeed)
async def list_notifications(
    current_user: User = Depends(get_current_user),
    collection: AsyncCollection = Depends(get_notifications_collection),
    limit: int = Query(20, ge=1, le=100),
    cursor: str | None = None,
    unread_only: bool = False,
):
    return await WebNotificationService.list_notifications(
        user_id=current_user.id,
        collection=collection,
        limit=limit,
        cursor=cursor,
        unread_only=unread_only,
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
async def get_unread_count(
    current_user: User = Depends(get_current_user),
    collection: AsyncCollection = Depends(get_notifications_collection),
):
    count = await WebNotificationService.unread_count(
        user_id=current_user.id, collection=collection
    )
    return UnreadCountResponse(count=count)


@router.post("/{notification_id}/read", response_model=MarkReadResponse)
async def mark_notification_read(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    collection: AsyncCollection = Depends(get_notifications_collection),
):
    await WebNotificationService.mark_read(
        user_id=current_user.id,
        notification_id=notification_id,
        collection=collection,
    )
    return MarkReadResponse(success=True)


@router.post("/read-all", response_model=MarkAllReadResponse)
async def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    collection: AsyncCollection = Depends(get_notifications_collection),
):
    return await WebNotificationService.mark_all_read(
        user_id=current_user.id, collection=collection
    )


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_notification(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    collection: AsyncCollection = Depends(get_notifications_collection),
):
    await WebNotificationService.delete_notification(
        user_id=current_user.id,
        notification_id=notification_id,
        collection=collection,
    )
