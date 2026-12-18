from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_moderator
from app.models.user import User
from app.schemas.ban import ModerationUserResponse

router = APIRouter(prefix="/moderation", tags=["Moderation"])


@router.get("/users/{user_id}", response_model=ModerationUserResponse)
async def get_moderation_user(
    user_id: int,
    current_user: User = Depends(require_moderator),
    db: AsyncSession = Depends(get_db),
) -> User:
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user
