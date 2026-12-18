from fastapi import APIRouter, Depends, File, UploadFile, Query, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.mongo import (
    get_activities_collection,
    get_chat_messages_collection,
    get_membership_collection,
)
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.core.redis_client import get_redis
from app.core.rate_limit import rate_limit
from app.core.storage import get_s3_client, get_s3_public_sign_client
from app.models.user import User
from app.schemas.user import PasswordUpdate, UserResponse, UserUpdate
from app.schemas.notifications import (
    NotificationPreferencesResponse,
    NotificationPreferencesUpdate,
)
from app.services.profile import ProfileService
from app.schemas.user_activity import (
    ActivitySectionResponse,
    MyActivitiesResponse,
    MyActivitySection,
)
from app.schemas.user_chat import (
    MyChatSection,
    MyChatsResponse,
    UserChatSectionResponse,
)
from app.services.user_activity import UserActivityService
from app.services.user_chat import UserChatService
from app.services.tag import TagService
from app.services.notification_preferences import NotificationPreferencesService

router = APIRouter(prefix="/user", tags=["рџҐё Profile"])
profile_service = ProfileService()


@router.get("/me", response_model=UserResponse)
async def get_me(
    current_user: User = Depends(get_current_user),
    s3_public_sign=Depends(get_s3_public_sign_client),
):
    return profile_service.to_user_response(current_user, s3_public_sign)


@router.get("/activities", response_model=MyActivitiesResponse)
async def get_my_activities(
    current_user: User = Depends(get_current_user),
    activities_col=Depends(get_activities_collection),
    membership_col=Depends(get_membership_collection),
    db: AsyncSession = Depends(get_db),
    s3_public_sign=Depends(get_s3_public_sign_client),
    limit_per_section: int = Query(10, ge=1, le=50),
):
    return await UserActivityService.list_my_activities(
        user_id=current_user.id,
        activities_col=activities_col,
        membership_col=membership_col,
        db=db,
        s3_public_sign=s3_public_sign,
        limit_per_section=limit_per_section,
    )


@router.get("/activities/{section}", response_model=ActivitySectionResponse)
async def get_my_activity_section(
    section: MyActivitySection,
    current_user: User = Depends(get_current_user),
    activities_col=Depends(get_activities_collection),
    membership_col=Depends(get_membership_collection),
    db: AsyncSession = Depends(get_db),
    s3_public_sign=Depends(get_s3_public_sign_client),
    limit: int = Query(20, ge=1, le=100),
    cursor: str | None = None,
):
    return await UserActivityService.list_section(
        user_id=current_user.id,
        section=section,
        activities_col=activities_col,
        membership_col=membership_col,
        db=db,
        s3_public_sign=s3_public_sign,
        limit=limit,
        cursor=cursor,
    )


@router.get("/chats", response_model=MyChatsResponse)
async def get_my_chats(
    current_user: User = Depends(get_current_user),
    activities_col=Depends(get_activities_collection),
    membership_col=Depends(get_membership_collection),
    chat_col=Depends(get_chat_messages_collection),
    limit_per_section: int = Query(10, ge=1, le=50),
):
    return await UserChatService.list_my_chats(
        user_id=current_user.id,
        activities_col=activities_col,
        membership_col=membership_col,
        chat_col=chat_col,
        limit_per_section=limit_per_section,
    )


@router.get("/chats/{section}", response_model=UserChatSectionResponse)
async def get_my_chat_section(
    section: MyChatSection,
    current_user: User = Depends(get_current_user),
    activities_col=Depends(get_activities_collection),
    membership_col=Depends(get_membership_collection),
    chat_col=Depends(get_chat_messages_collection),
    limit: int = Query(20, ge=1, le=100),
    cursor: str | None = None,
):
    return await UserChatService.list_section(
        user_id=current_user.id,
        section=section,
        activities_col=activities_col,
        membership_col=membership_col,
        chat_col=chat_col,
        limit=limit,
        cursor=cursor,
    )


@router.patch("/me", response_model=UserResponse)
async def update_me(
    data: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    s3_public_sign=Depends(get_s3_public_sign_client),
):
    user = await profile_service.update_user(current_user.id, data, db)
    return profile_service.to_user_response(user, s3_public_sign)


@router.patch("/password")
async def update_password(
    data: PasswordUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    ip = request.client.host if request.client else "unknown"
    await rate_limit(
        redis,
        f"rate_limit:password_update:ip:{ip}",
        settings.RATE_LIMIT_PASSWORD_UPDATE_LIMIT,
        settings.RATE_LIMIT_PASSWORD_UPDATE_WINDOW,
    )
    await rate_limit(
        redis,
        f"rate_limit:password_update:user:{current_user.id}",
        settings.RATE_LIMIT_PASSWORD_UPDATE_LIMIT,
        settings.RATE_LIMIT_PASSWORD_UPDATE_WINDOW,
    )
    await profile_service.update_password(current_user.id, data, db, redis)
    return {"message": "Password updated successfully"}


@router.patch("/avatar", response_model=UserResponse)
async def update_avatar(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    s3=Depends(get_s3_client),
    s3_public_sign=Depends(get_s3_public_sign_client),
):
    ip = request.client.host if request.client else "unknown"
    await rate_limit(
        redis,
        f"rate_limit:upload_avatar:ip:{ip}",
        settings.RATE_LIMIT_UPLOAD_IMAGE_LIMIT,
        settings.RATE_LIMIT_UPLOAD_IMAGE_WINDOW,
    )
    await rate_limit(
        redis,
        f"rate_limit:upload_avatar:user:{current_user.id}",
        settings.RATE_LIMIT_UPLOAD_IMAGE_LIMIT,
        settings.RATE_LIMIT_UPLOAD_IMAGE_WINDOW,
    )
    user = await profile_service.upload_avatar(file, current_user.id, db, s3)
    return profile_service.to_user_response(user, s3_public_sign)


@router.patch("/banner", response_model=UserResponse)
async def update_banner(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    s3=Depends(get_s3_client),
    s3_public_sign=Depends(get_s3_public_sign_client),
):
    ip = request.client.host if request.client else "unknown"
    await rate_limit(
        redis,
        f"rate_limit:upload_banner:ip:{ip}",
        settings.RATE_LIMIT_UPLOAD_IMAGE_LIMIT,
        settings.RATE_LIMIT_UPLOAD_IMAGE_WINDOW,
    )
    await rate_limit(
        redis,
        f"rate_limit:upload_banner:user:{current_user.id}",
        settings.RATE_LIMIT_UPLOAD_IMAGE_LIMIT,
        settings.RATE_LIMIT_UPLOAD_IMAGE_WINDOW,
    )
    user = await profile_service.upload_banner(file, current_user.id, db, s3)
    return profile_service.to_user_response(user, s3_public_sign)


@router.post("/tags/{tag_name}/favorite", summary="Add/Delete tag favorite")
async def toggle_favorite_tag(
    tag_name: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await TagService.tag_toggle(tag_name, db, current_user)


@router.get("/notification-preferences", response_model=NotificationPreferencesResponse)
async def get_notification_preferences(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await NotificationPreferencesService.get_preferences(current_user.id, db)


@router.patch(
    "/notification-preferences", response_model=NotificationPreferencesResponse
)
async def update_notification_preferences(
    data: NotificationPreferencesUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await NotificationPreferencesService.update_preferences(
        current_user.id, data, db
    )
