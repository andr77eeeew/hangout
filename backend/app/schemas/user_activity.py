from enum import Enum

from pydantic import BaseModel, Field

from app.schemas.activity import ActivityResponse


class MyActivitySection(str, Enum):
    created = "created"
    participating = "participating"
    started = "started"
    ended = "ended"
    archived = "archived"


class ActivitySectionResponse(BaseModel):
    items: list[ActivityResponse] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class MyActivitiesResponse(BaseModel):
    created: ActivitySectionResponse
    participating: ActivitySectionResponse
    started: ActivitySectionResponse
    ended: ActivitySectionResponse
    archived: ActivitySectionResponse
