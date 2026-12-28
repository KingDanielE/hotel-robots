"""Models for one orchestrated lift ride."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.jobs import utc_now


@dataclass(frozen=True)
class LiftRideRequest:
    job_id: str
    robot_id: str
    lift_id: str
    pickup_floor: int
    destination_floor: int
    destination_level: int
    final_destination: Optional[str] = None
    run_id: str = field(default_factory=lambda: uuid4().hex)
    workflow_run_id: Optional[str] = None
    assignment_generation: Optional[int] = None


@dataclass(frozen=True)
class LiftRideEvent:
    name: str
    message: str
    timestamp: datetime = field(default_factory=utc_now)
    metadata: dict = field(default_factory=dict)


@dataclass
class LiftRideResult:
    success: bool
    job_id: str
    robot_id: str
    lift_id: str
    reservation_id: Optional[str] = None
    failure_reason: Optional[str] = None
    outcome: str = 'failed'
    events: list[LiftRideEvent] = field(default_factory=list)

    def add_event(self, name: str, message: str, metadata: Optional[dict] = None) -> None:
        self.events.append(LiftRideEvent(name=name, message=message, metadata=metadata or {}))
