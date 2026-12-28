"""Application-level lift reservation records."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.constants import LiftReservationState
from app.domain.jobs import utc_now


class InvalidLiftReservationTransition(ValueError):
    """Raised when lift ownership moves backward or reactivates after release."""


ALLOWED_RESERVATION_TRANSITIONS = {
    LiftReservationState.RESERVED: {
        LiftReservationState.BOARDING,
        LiftReservationState.RELEASING,
        LiftReservationState.RELEASED,
    },
    LiftReservationState.BOARDING: {
        LiftReservationState.RIDING,
        LiftReservationState.RELEASING,
        LiftReservationState.RELEASED,
    },
    LiftReservationState.RIDING: {
        LiftReservationState.ALIGHTING,
        LiftReservationState.RELEASING,
        LiftReservationState.RELEASED,
    },
    LiftReservationState.ALIGHTING: {
        LiftReservationState.RELEASING,
        LiftReservationState.RELEASED,
    },
    LiftReservationState.RELEASING: {LiftReservationState.RELEASED},
    LiftReservationState.RELEASED: set(),
}


@dataclass
class LiftReservation:
    lift_id: str
    robot_id: str
    job_id: str
    pickup_floor: int
    destination_floor: int
    assignment_generation: Optional[int] = None
    run_id: Optional[str] = None
    id: str = field(default_factory=lambda: f"lift_res_{uuid4().hex[:12]}")
    state: LiftReservationState = LiftReservationState.RESERVED
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    released_at: Optional[datetime] = None

    @property
    def active(self) -> bool:
        return self.state != LiftReservationState.RELEASED

    def transition_to(self, state: LiftReservationState) -> None:
        if state == self.state:
            return
        if state not in ALLOWED_RESERVATION_TRANSITIONS[self.state]:
            raise InvalidLiftReservationTransition(
                f"cannot transition lift reservation {self.id} from {self.state.value} to {state.value}"
            )
        self.state = state
        self.updated_at = utc_now()
        if state == LiftReservationState.RELEASED:
            self.released_at = self.updated_at


@dataclass
class LiftWaitRequest:
    """Durable place in a lift queue; current priority lives on the job."""

    lift_id: str
    job_id: str
    robot_id: str
    assignment_generation: int
    pickup_floor: int
    destination_floor: int
    sequence: int
    run_id: str
    id: str = field(default_factory=lambda: f"lift_wait_{uuid4().hex[:12]}")
    enqueued_at: datetime = field(default_factory=utc_now)
    status: str = "waiting"
    finished_at: Optional[datetime] = None
    reservation_id: Optional[str] = None
    reason_code: Optional[str] = None
    reason: Optional[str] = None
    waited_s: Optional[float] = None
    route_revision: int = 0
    previous_lift_id: Optional[str] = None
    reroute_reason: Optional[str] = None
    routing_status: str = "waiting_for_lift"
    eligible_lift_ids: list[str] = field(default_factory=list)
