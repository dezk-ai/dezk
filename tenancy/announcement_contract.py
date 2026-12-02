"""ADR 0208: closed announcement read seam; identity is supplied by the adapter."""
from typing import TypedDict


class AnnouncementItem(TypedDict):
    id: str
    revision: int
    title: str
    message: str
    scope: str
    issuer: str
    importance: str
    starts_at: str
    ends_at: str
    popup_due: bool


class AnnouncementFeed(TypedDict):
    server_now: str
    poll_after_seconds: float
    announcements: list[AnnouncementItem]
