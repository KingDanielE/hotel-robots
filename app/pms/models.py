"""PMS-facing data shapes."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


def pms_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class PmsRoom:
    room: str
    floor: int
    occupied: bool
    guest: str
    vip: bool = False

    def to_dict(self) -> dict:
        return {
            "room": self.room,
            "floor": self.floor,
            "occupied": self.occupied,
            "guest": self.guest,
            "vip": self.vip,
        }


@dataclass(frozen=True)
class PmsRequest:
    id: str
    t: int
    room: str
    text: str
    channel: str
    priority_hint: Optional[str] = None
    created_at: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "room": self.room,
            "text": self.text,
            "channel": self.channel,
            "priority_hint": self.priority_hint,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class PmsRequestPage:
    items: list[PmsRequest]
    next_cursor: str
    has_more: bool

    def to_dict(self) -> dict:
        return {
            "items": [item.to_dict() for item in self.items],
            "next_cursor": self.next_cursor,
            "has_more": self.has_more,
        }


@dataclass
class PmsStatusUpdate:
    request_id: str
    status: str
    note: str
    updated_at: datetime = field(default_factory=pms_now)

    def to_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "status": self.status,
            "note": self.note,
            "updated_at": self.updated_at.isoformat(),
        }
