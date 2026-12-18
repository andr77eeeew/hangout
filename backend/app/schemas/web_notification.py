from datetime import datetime
from enum import Enum
from typing import Any, Annotated

from pydantic import BaseModel, BeforeValidator, Field, field_validator

PyObjectId = Annotated[str, BeforeValidator(str)]


class WebNotificationType(str, Enum):
    membership_request = "membership_request"
    membership_approved = "membership_approved"
    membership_rejected = "membership_rejected"
    member_kicked = "member_kicked"
    activity_reminder = "activity_reminder"
    activity_canceled = "activity_canceled"
    tag_match = "tag_match"
    report_resolved = "report_resolved"
    report_dismissed = "report_dismissed"
    system = "system"


class WebNotificationPriority(str, Enum):
    low = "low"
    normal = "normal"
    high = "high"


class WebNotificationResponse(BaseModel):
    id: PyObjectId = Field(alias="_id")
    type: WebNotificationType
    title: str
    body: str
    data: dict[str, Any] = Field(default_factory=dict)
    priority: WebNotificationPriority = WebNotificationPriority.normal
    read_at: datetime | None = None
    created_at: datetime
    expires_at: datetime

    @field_validator("read_at", "created_at", "expires_at", mode="before")
    @classmethod
    def ensure_datetime_timezone(cls, value):
        return value


class WebNotificationFeed(BaseModel):
    items: list[WebNotificationResponse] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class UnreadCountResponse(BaseModel):
    count: int


class MarkAllReadResponse(BaseModel):
    updated_count: int


class MarkReadResponse(BaseModel):
    success: bool = True
