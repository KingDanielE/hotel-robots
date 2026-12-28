"""Durable ownership of a robot after its service job is cancelled."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.jobs import utc_now


RECOVERY_PHASES = frozenset({
    'requested', 'stabilizing', 'ready_to_start', 'returning',
    'waiting_for_lift', 'riding', 'awaiting_cargo', 'ready_to_release',
    'manual_required', 'restart_quarantined', 'completed',
})
TERMINAL_RECOVERY_PHASES = frozenset({'completed'})
CARGO_STATES = frozenset({'empty', 'loaded', 'unknown', 'reconciled'})


@dataclass
class CancellationRecovery:
    original_job_id: str
    robot_id: str
    original_assignment_generation: int
    requested_by: str
    reason: str
    id: str = field(default_factory=lambda: f'recovery_{uuid4().hex[:12]}')
    requested_at: datetime = field(default_factory=utc_now)
    phase: str = 'requested'
    revision: int = 0
    recovery_job_id: Optional[str] = None
    recovery_assignment_generation: Optional[int] = None
    origin_point: Optional[str] = None
    origin_level: Optional[int] = None
    target_point: Optional[str] = None
    target_level: Optional[int] = None
    target_reason: Optional[str] = None
    cargo_state: str = 'unknown'
    cargo_confirmation_required: bool = True
    active_reservation_id: Optional[str] = None
    stabilizing_run_id: Optional[str] = None
    stabilizing_command_id: Optional[str] = None
    housekeeping_handoff_id: Optional[str] = None
    maintenance_handoff_ids: list[str] = field(default_factory=list)
    failure_reason: Optional[str] = None
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[datetime] = None
    confirmation_note: Optional[str] = None
    completed_at: Optional[datetime] = None

    def transition(self, phase: str) -> None:
        if phase not in RECOVERY_PHASES:
            raise ValueError(f'unsupported recovery phase {phase}')
        if self.phase == 'completed' and phase != 'completed':
            raise ValueError('completed recovery cannot restart')
        if self.phase in {'manual_required', 'restart_quarantined'} and phase not in {
            self.phase, 'completed', 'restart_quarantined',
        }:
            raise ValueError('manual recovery cannot restart automatically')
        if phase != self.phase:
            self.phase = phase
            self.revision += 1
            if phase == 'completed':
                self.completed_at = utc_now()
