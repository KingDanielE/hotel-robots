"""Request and result models for dispatch decisions."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from app.domain.constants import JobSource, Priority, StrEnum, Team
from app.domain.jobs import utc_now


class DispatchAction(StrEnum):
    ASSIGNED = "assigned"
    QUEUED = "queued"
    HANDOFF = "handoff"
    REJECTED = "rejected"
    NEEDS_CLARIFICATION = "needs_clarification"
    DUPLICATE = "duplicate"
    FAILED = "failed"


@dataclass(frozen=True)
class GuestDeliveryRequest:
    source: JobSource
    room: Optional[str]
    item_text: str
    priority: Priority = Priority.NORMAL
    pms_request_id: Optional[str] = None
    weight_kg: Optional[float] = None
    is_hot: bool = False
    is_open: bool = False
    contains_alcohol: bool = False
    requires_signature: bool = False
    requires_id_check: bool = False
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class LogisticsRequest:
    origin_point: str
    destination_point: str
    target_level: int
    load_description: str
    origin_level: int = 1
    destination_level: Optional[int] = None
    priority: Priority = Priority.NORMAL
    requested_by: str = "staff"
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DispatchEvent:
    name: str
    message: str
    timestamp: datetime = field(default_factory=utc_now)
    metadata: dict = field(default_factory=dict)


@dataclass
class DispatchResult:
    action: DispatchAction
    reason: str
    job_id: Optional[str] = None
    robot_id: Optional[str] = None
    handoff_id: Optional[str] = None
    team: Optional[Team] = None
    pms_status: Optional[str] = None
    created_job: bool = False
    events: list[DispatchEvent] = field(default_factory=list)
    audit_tags: list[str] = field(default_factory=list)

    def add_event(self, name: str, message: str, metadata: Optional[dict] = None) -> None:
        self.events.append(DispatchEvent(name=name, message=message, metadata=metadata or {}))
