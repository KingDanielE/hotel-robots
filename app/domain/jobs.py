"""Job records and state transitions."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from app.domain.constants import JobSource, JobState, JobType, Priority, Team


class InvalidJobTransition(ValueError):
    """Raised when a job is moved through an illegal state transition."""


ALLOWED_TRANSITIONS: dict[JobState, set[JobState]] = {
    JobState.NEW: {JobState.QUEUED, JobState.ASSIGNED, JobState.WITH_HUMAN, JobState.FAILED},
    JobState.QUEUED: {JobState.ASSIGNED, JobState.WITH_HUMAN, JobState.FAILED},
    JobState.ASSIGNED: {JobState.AT_DOOR, JobState.WITH_HUMAN, JobState.FAILED},
    JobState.AT_DOOR: {JobState.DONE, JobState.WITH_HUMAN, JobState.FAILED},
    JobState.WITH_HUMAN: {JobState.DONE, JobState.FAILED},
    JobState.FAILED: {JobState.WITH_HUMAN},
    JobState.DONE: set(),
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class JobEvent:
    timestamp: datetime
    actor: str
    message: str
    metadata: dict = field(default_factory=dict)


@dataclass
class Job:
    type: JobType
    source: JobSource
    item_text: str
    id: str = field(default_factory=lambda: f"job_{uuid4().hex[:12]}")
    state: JobState = JobState.NEW
    priority: Priority = Priority.NORMAL
    dispatch_sequence: Optional[int] = None
    batch_id: Optional[str] = None
    batch_input_index: Optional[int] = None
    pms_request_id: Optional[str] = None
    room: Optional[str] = None
    origin_point: Optional[str] = None
    destination_point: Optional[str] = None
    origin_level: Optional[int] = None
    destination_level: Optional[int] = None
    target_level: Optional[int] = None
    load_description: Optional[str] = None
    parent_job_id: Optional[str] = None
    cancellation_recovery_id: Optional[str] = None
    cancelled_at: Optional[datetime] = None
    cancelled_by: Optional[str] = None
    cargo_origin_point: Optional[str] = None
    cargo_origin_level: Optional[int] = None
    assigned_robot_id: Optional[str] = None
    assigned_team: Optional[Team] = None
    failure_reason: Optional[str] = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    history: list[JobEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.history:
            self.add_event("system", "job created", {"state": self.state.value})

    @classmethod
    def guest_delivery(
        cls,
        *,
        room: str,
        item_text: str,
        source: JobSource,
        pms_request_id: Optional[str] = None,
        priority: Priority = Priority.NORMAL,
    ) -> "Job":
        job_type = JobType.PMS_DELIVERY if source == JobSource.PMS else JobType.CHAT_DELIVERY
        return cls(
            type=job_type,
            source=source,
            item_text=item_text,
            room=room,
            pms_request_id=pms_request_id,
            priority=priority,
        )

    @classmethod
    def logistics_run(
        cls,
        *,
        origin_point: str,
        destination_point: str,
        target_level: int,
        load_description: str,
        origin_level: int = 1,
        destination_level: Optional[int] = None,
        priority: Priority = Priority.NORMAL,
    ) -> "Job":
        resolved_destination_level = destination_level if destination_level is not None else target_level
        return cls(
            type=JobType.LOGISTICS_RUN,
            source=JobSource.CHAT,
            item_text=load_description,
            origin_point=origin_point,
            destination_point=destination_point,
            origin_level=origin_level,
            destination_level=resolved_destination_level,
            target_level=resolved_destination_level,
            load_description=load_description,
            priority=priority,
        )

    def add_event(self, actor: str, message: str, metadata: Optional[dict] = None) -> None:
        self.history.append(JobEvent(utc_now(), actor, message, metadata or {}))

    def transition_to(
        self,
        new_state: JobState,
        *,
        actor: str = "system",
        message: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        if new_state not in ALLOWED_TRANSITIONS[self.state]:
            raise InvalidJobTransition(f"cannot transition job {self.id} from {self.state.value} to {new_state.value}")

        old_state = self.state
        self.state = new_state
        self.updated_at = utc_now()
        event_metadata = {"from": old_state.value, "to": new_state.value}
        if metadata:
            event_metadata.update(metadata)
        self.add_event(actor, message or f"job moved to {new_state.value}", event_metadata)

    def assign_robot(self, robot_id: str) -> None:
        self.assigned_robot_id = robot_id
        self.transition_to(JobState.ASSIGNED, message=f"assigned to robot {robot_id}")

    def handoff_to(self, team: Team, reason: str) -> None:
        self.assigned_team = team
        self.failure_reason = reason
        self.transition_to(
            JobState.WITH_HUMAN,
            message=f"handed to {team.value}: {reason}",
            metadata={"team": team.value, "reason": reason},
        )

    def fail(self, reason: str) -> None:
        self.failure_reason = reason
        self.transition_to(JobState.FAILED, message=f"job failed: {reason}", metadata={"reason": reason})
