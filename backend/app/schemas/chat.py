import unicodedata
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

PyObjectId = Annotated[str, BeforeValidator(str)]


# Invisible / formatting code points that .strip() does NOT remove because
# Python's str.isspace() returns False for category Cf characters.
_ZERO_WIDTH_CHARS = "​‌‍⁠﻿᠎"
_ZERO_WIDTH_TRANSLATE = str.maketrans({c: None for c in _ZERO_WIDTH_CHARS})


def normalize_chat_text(value: str) -> str:
    """Normalize user-supplied chat text:
    1. Apply Unicode NFC so visually identical strings are byte-identical.
    2. Strip zero-width chars that pass length validation but render as empty.
    3. Trim whitespace (covers ASCII + Unicode space classes).
    """
    if not isinstance(value, str):
        return value
    normalized = unicodedata.normalize("NFC", value)
    normalized = normalized.translate(_ZERO_WIDTH_TRANSLATE)
    return normalized.strip()


class MessageType(str, Enum):
    text = "text"
    system = "system"


class ClientChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(..., min_length=1, max_length=2000)

    @field_validator("content", mode="before")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        return normalize_chat_text(value)


class ChatMessageResponse(BaseModel):
    id: PyObjectId = Field(alias="_id")
    activity_id: PyObjectId
    user_id: int
    username: str
    avatar_url: str | None = None
    content: str
    message_type: MessageType
    created_at: datetime

    @field_validator("created_at", mode="before")
    @classmethod
    def ensure_timezone_aware(cls, value: datetime) -> datetime:
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class ChatHistoryResponse(BaseModel):
    items: list[ChatMessageResponse]
    next_cursor: str | None = None
    has_more: bool


class WebSocketEvent(str, Enum):
    message = "message"
    system = "system"
    member_count = "member_count"
    error = "error"


class SystemEventType(str, Enum):
    join = "join"  # type: ignore[assignment]
    leave = "leave"
    kicked = "kicked"


class WebSocketSystemData(BaseModel):
    content: str
    type: SystemEventType


class WebSocketMemberCountData(BaseModel):
    online_count: int


class WebSocketErrorData(BaseModel):
    detail: str


class WebSocketEnvelope(BaseModel):
    event: WebSocketEvent
    data: (
        ChatMessageResponse
        | WebSocketSystemData
        | WebSocketMemberCountData
        | WebSocketErrorData
    )
