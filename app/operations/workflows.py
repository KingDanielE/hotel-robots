"""Observable, interruptible background job execution records."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.jobs import utc_now


@dataclass
class WorkflowRecord:
    job_id: str
    robot_id: str
    assignment_generation: int = 0
    run_id: str = field(default_factory=lambda: f'workflow_{uuid4().hex[:12]}')
    recovery_id: Optional[str] = None
    committed_command_id: Optional[str] = None
    committed_command_kind: Optional[str] = None
    phase: str = "starting"
    status: str = "active"
    started_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    failure_reason: Optional[str] = None
    result: Optional[dict] = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    graceful_cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    loaded_event: threading.Event = field(default_factory=threading.Event, repr=False)
    thread: Optional[threading.Thread] = field(default=None, repr=False)

    def set_phase(self, phase: str) -> None:
        self.phase = phase
        self.updated_at = utc_now()

    def finish(self, result: dict) -> None:
        self.result = result
        self.status = "completed" if result.get("success") else "failed"
        self.failure_reason = result.get("failure_reason")
        self.updated_at = utc_now()

    def cancel(self, reason: str) -> None:
        self.cancel_event.set()
        self.status = "cancelled"
        self.failure_reason = reason
        self.updated_at = utc_now()

    def graceful_cancel(self, reason: str) -> None:
        self.graceful_cancel_event.set()
        self.cancel_event.set()
        self.status = 'stabilizing'
        self.failure_reason = reason
        self.updated_at = utc_now()

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "robot_id": self.robot_id,
            "assignment_generation": self.assignment_generation,
            "run_id": self.run_id,
            "phase": self.phase,
            "status": self.status,
            "failure_reason": self.failure_reason,
            "started_at": self.started_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }
