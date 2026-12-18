from datetime import datetime

from pydantic import BaseModel, EmailStr, field_validator

from app.models.user import UserRole
from app.schemas.validators import ValidPassword, ValidUsername


class UserCreate(BaseModel):
    username: ValidUsername
    email: EmailStr
    password: ValidPassword


class TagResponse(BaseModel):
    id: int
    name: str

    model_config = {"from_attributes": True}


class UserResponse(BaseModel):
    id: int
    username: str
    avatar: str | None = None
    banner: str | None = None
    email: str
    bio: str | None = None
    created_at: datetime
    is_banned: bool = False
    user_role: UserRole = UserRole.client
    created_activities_count: int = 0
    visited_activities_count: int = 0

    favorite_tags: list[TagResponse] = []

    @field_validator(
        "created_activities_count", "visited_activities_count", mode="before"
    )
    @classmethod
    def default_counter(cls, value):
        return 0 if value is None else value

    @field_validator("user_role", mode="before")
    @classmethod
    def default_user_role(cls, value):
        return UserRole.client if value is None else value

    model_config = {"from_attributes": True}

    @field_validator("is_banned", mode="before")
    @classmethod
    def default_is_banned(cls, value: bool | None) -> bool:
        if value is None:
            return False
        return value


class PublicUserProfileResponse(BaseModel):
    id: int
    username: str
    avatar: str | None = None
    banner: str | None = None
    bio: str | None = None
    created_at: datetime
    created_activities_count: int = 0
    visited_activities_count: int = 0
    favorite_tags: list[TagResponse] = []

    @field_validator(
        "created_activities_count", "visited_activities_count", mode="before"
    )
    @classmethod
    def default_counter(cls, value):
        return 0 if value is None else value

    model_config = {"from_attributes": True}


class UserUpdate(BaseModel):
    username: ValidUsername | None = None
    email: EmailStr | None = None
    bio: str | None = None


class PasswordUpdate(BaseModel):
    old_password: str
    new_password: ValidPassword
