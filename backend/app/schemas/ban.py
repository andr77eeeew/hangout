from datetime import datetime

from pydantic import BaseModel, Field

from app.models.user import UserRole


class BanUserRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)
    duration_days: int | None = Field(default=None, ge=1, le=3650)


class UnbanUserRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ModerationUserResponse(BaseModel):
    id: int
    username: str
    email: str
    avatar: str | None = None
    banner: str | None = None
    bio: str | None = None
    user_role: UserRole
    is_active: bool
    is_banned: bool
    ban_reason: str | None = None
    banned_at: datetime | None = None
    banned_until: datetime | None = None
    banned_by_id: int | None = None
    unban_reason: str | None = None
    unbanned_at: datetime | None = None
    unbanned_by_id: int | None = None
    created_at: datetime

    model_config = {"from_attributes": True}
