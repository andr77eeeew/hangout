from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from app.schemas.activity import ActivityStatus
from app.schemas.chat import ChatMessageResponse

PyObjectId = Annotated[str, BeforeValidator(str)]


class MyChatSection(str, Enum):
    created = "created"
    participating = "participating"
    ended = "ended"
    archived = "archived"


class UserChatItem(BaseModel):
    activity_id: PyObjectId
    title: str
    status: ActivityStatus
    last_message: ChatMessageResponse | None = None
    last_message_at: datetime | None = None
    unread_count: int = 0

    @field_validator("last_message_at", mode="before")
    @classmethod
    def ensure_timezone_aware(cls, value: datetime | None) -> datetime | None:
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class UserChatSectionResponse(BaseModel):
    items: list[UserChatItem] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class MyChatsResponse(BaseModel):
    created: UserChatSectionResponse
    participating: UserChatSectionResponse
    ended: UserChatSectionResponse
    archived: UserChatSectionResponse
