"""Human handoff records."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.constants import HandoffStatus, Team
from app.domain.jobs import utc_now


@dataclass
class Handoff:
    job_id: Optional[str]
    team: Team
    reason: str
    id: str = field(default_factory=lambda: f"handoff_{uuid4().hex[:12]}")
    status: HandoffStatus = HandoffStatus.OPEN
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    related_robot_id: Optional[str] = None
    related_lift_id: Optional[str] = None
    pms_status_required: Optional[str] = None

    def acknowledge(self) -> None:
        self.status = HandoffStatus.ACKNOWLEDGED
        self.updated_at = utc_now()

    def resolve(self) -> None:
        self.status = HandoffStatus.RESOLVED
        self.updated_at = utc_now()
