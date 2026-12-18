from fastapi import APIRouter, Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_moderator
from app.core.rate_limit import rate_limit
from app.core.redis_client import get_redis
from app.core.storage import get_s3_public_sign_client
from app.models.user import User
from app.schemas.ban import BanUserRequest, ModerationUserResponse, UnbanUserRequest
from app.schemas.user import PublicUserProfileResponse
from app.services.ban import BanService
from app.services.profile import ProfileService

router = APIRouter(prefix="/users", tags=["👤 Users & Moderation"])


@router.get("/{user_id}/profile", response_model=PublicUserProfileResponse)
async def get_user_profile(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    s3_public_sign=Depends(get_s3_public_sign_client),
) -> PublicUserProfileResponse:
    return await ProfileService.get_public_profile(user_id, db, s3_public_sign)


@router.post("/{user_id}/ban", response_model=ModerationUserResponse)
async def ban_user(
    user_id: int,
    payload: BanUserRequest,
    request: Request,
    current_user: User = Depends(require_moderator),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> User:
    ip = request.client.host if request.client else "unknown"
    await rate_limit(
        redis,
        f"rate_limit:moderation:ban:ip:{ip}",
        settings.RATE_LIMIT_MODERATION_LIMIT,
        settings.RATE_LIMIT_MODERATION_WINDOW,
    )
    await rate_limit(
        redis,
        f"rate_limit:moderation:ban:user:{current_user.id}",
        settings.RATE_LIMIT_MODERATION_LIMIT,
        settings.RATE_LIMIT_MODERATION_WINDOW,
    )
    return await BanService.ban_user(
        user_id=user_id,
        moderator=current_user,
        reason=payload.reason,
        db=db,
        redis=redis,
        duration_days=payload.duration_days,
    )


@router.post("/{user_id}/unban", response_model=ModerationUserResponse)
async def unban_user(
    user_id: int,
    payload: UnbanUserRequest,
    request: Request,
    current_user: User = Depends(require_moderator),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> User:
    ip = request.client.host if request.client else "unknown"
    await rate_limit(
        redis,
        f"rate_limit:moderation:unban:ip:{ip}",
        settings.RATE_LIMIT_MODERATION_LIMIT,
        settings.RATE_LIMIT_MODERATION_WINDOW,
    )
    await rate_limit(
        redis,
        f"rate_limit:moderation:unban:user:{current_user.id}",
        settings.RATE_LIMIT_MODERATION_LIMIT,
        settings.RATE_LIMIT_MODERATION_WINDOW,
    )
    return await BanService.unban_user(
        user_id=user_id,
        moderator=current_user,
        reason=payload.reason,
        db=db,
    )
