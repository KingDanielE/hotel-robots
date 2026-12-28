"""In-memory backend state and invariant checks."""

import threading
from uuid import uuid4
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.domain.constants import HandoffStatus, JobState, JobType, LiftReservationState, Priority, RobotKind, RobotState, Team
from app.domain.handoffs import Handoff
from app.domain.jobs import Job
from app.domain.lifts import LiftReservation, LiftWaitRequest
from app.domain.recovery import CancellationRecovery, RECOVERY_PHASES, CARGO_STATES
from app.domain.jobs import utc_now
from app.domain.robots import Robot, default_fleet
from app.domain.rooms import RoomValidationError, parse_room


class StateError(ValueError):
    """Raised when an operation would make backend state inconsistent."""


class DuplicatePmsRequestError(StateError):
    """Raised when a PMS request id is already associated with a job."""


class StateInvariantError(StateError):
    """Raised when an invariant check fails."""


@dataclass
class SystemState:
    jobs: dict[str, Job] = field(default_factory=dict)
    robots: dict[str, Robot] = field(default_factory=lambda: {robot.id: robot for robot in default_fleet()})
    handoffs: dict[str, Handoff] = field(default_factory=dict)
    lift_reservations: dict[str, LiftReservation] = field(default_factory=dict)
    lift_wait_requests: dict[str, LiftWaitRequest] = field(default_factory=dict)
    cancellation_recoveries: dict[str, CancellationRecovery] = field(default_factory=dict)
    next_dispatch_sequence: int = 1
    batch_receipts: dict[str, dict] = field(default_factory=dict)
    next_lift_wait_sequence: int = 1
    lift_queue_revisions: dict[int, int] = field(default_factory=dict)
    lift_routing_holds: dict[str, str] = field(default_factory=dict)
    lift_health: dict[str, dict] = field(default_factory=dict)
    lift_incidents: dict[str, dict] = field(default_factory=dict)
    processed_pms_request_ids: set[str] = field(default_factory=set)
    # One re-entrant lock owns all aggregate mutations.  The HTTP server is
    # threaded and a lift reservation must be a check-and-create operation,
    # otherwise two simultaneous rides can both observe an empty car.
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)
    lift_wait_events: dict[str, threading.Event] = field(default_factory=dict, repr=False, compare=False)
    lift_run_claims: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    execution_claims: dict[str, tuple[str, int, str]] = field(default_factory=dict, repr=False, compare=False)
    command_permits: dict[str, dict] = field(default_factory=dict, repr=False, compare=False)

    def claim_execution(self, robot_id: str, job_id: str, generation: int, run_id: str) -> None:
        with self.lock:
            self.require_assignment(robot_id, job_id, generation)
            claim = (job_id, generation, run_id)
            existing = self.execution_claims.get(robot_id)
            if existing and existing != claim:
                raise StateError(f'robot {robot_id} already has an execution owner')
            self.execution_claims[robot_id] = claim

    def require_execution(self, robot_id: str, job_id: str, generation: int, run_id: str) -> None:
        with self.lock:
            self.require_assignment(robot_id, job_id, generation)
            if self.execution_claims.get(robot_id) != (job_id, generation, run_id):
                raise StateError('stale execution claim; movement authority revoked')

    def finish_execution(self, robot_id: str, job_id: str, generation: int, run_id: str) -> None:
        with self.lock:
            if self.execution_claims.get(robot_id) == (job_id, generation, run_id):
                self.execution_claims.pop(robot_id, None)
                self.command_permits.pop(robot_id, None)

    def issue_command(self, robot_id: str, job_id: str, generation: int,
                      run_id: str, kind: str, target: str, reservation_id=None,
                      physical_continuation: bool = False) -> str:
        with self.lock:
            self.require_execution(robot_id, job_id, generation, run_id)
            job = self.jobs[job_id]
            if job.cancelled_at or job.state not in {JobState.ASSIGNED, JobState.AT_DOOR}:
                owner = self.lift_reservations.get(reservation_id) if reservation_id else None
                if not (physical_continuation and owner and owner.active and
                    owner.robot_id == robot_id and owner.job_id == job_id and
                    owner.assignment_generation == generation and
                    self.lift_run_claims.get(job_id) == owner.run_id and
                    owner.state in {LiftReservationState.BOARDING, LiftReservationState.RIDING,
                                    LiftReservationState.ALIGHTING}):
                    raise StateError('service authority revoked before command commitment')
            if robot_id in self.command_permits:
                raise StateError('previous robot command has not settled')
            command_id = f'command_{uuid4().hex[:12]}'
            self.command_permits[robot_id] = {
                'robot_id': robot_id, 'job_id': job_id, 'generation': generation,
                'run_id': run_id, 'command_id': command_id, 'kind': kind,
                'target': target, 'reservation_id': reservation_id,
            }
            return command_id

    def finish_command(self, robot_id: str, command_id: str) -> None:
        with self.lock:
            if self.command_permits.get(robot_id, {}).get('command_id') == command_id:
                self.command_permits.pop(robot_id, None)

    def recovery_event(self, recovery: CancellationRecovery, action: str, **facts) -> None:
        with self.lock:
            recovery.revision += 1
            job = self.jobs[recovery.original_job_id]
            job.add_event('cancellation_recovery', action.replace('_', ' '), {
                'recovery_event': action, 'event_id': f'recovery_event_{uuid4().hex[:12]}',
                'recovery_id': recovery.id, 'recovery_revision': recovery.revision,
                'robot_id': recovery.robot_id, 'original_job_id': recovery.original_job_id,
                'recovery_job_id': recovery.recovery_job_id,
                'original_generation': recovery.original_assignment_generation,
                'recovery_generation': recovery.recovery_assignment_generation,
                'phase': recovery.phase, 'cargo_state': recovery.cargo_state,
                'target_point': recovery.target_point, 'target_level': recovery.target_level,
                **facts,
            })
            self.checkpoint()

    def checkpoint(self):
        store = getattr(self, 'store', None)
        if store:
            with self.lock:
                store.save()

    @contextmanager
    def transaction(self):
        store = getattr(self, 'store', None)
        if store:
            with store.transaction():
                yield
        else:
            with self.lock:
                yield

    def add_job(self, job: Job) -> Job:
        with self.lock:
            if job.id in self.jobs:
                raise StateError(f"job {job.id} already exists")
            if job.pms_request_id and self.has_pms_request(job.pms_request_id):
                raise DuplicatePmsRequestError(f"PMS request {job.pms_request_id} has already been processed")

            if job.dispatch_sequence is None:
                job.dispatch_sequence = self.next_dispatch_sequence
                self.next_dispatch_sequence += 1
            elif (isinstance(job.dispatch_sequence, bool) or not isinstance(job.dispatch_sequence, int) or
                  job.dispatch_sequence < 1 or any(item.dispatch_sequence == job.dispatch_sequence for item in self.jobs.values())):
                raise StateError('invalid or duplicate dispatch sequence')
            else:
                self.next_dispatch_sequence = max(self.next_dispatch_sequence, job.dispatch_sequence + 1)

            self.jobs[job.id] = job
            if job.pms_request_id:
                self.processed_pms_request_ids.add(job.pms_request_id)
            return job

    def has_pms_request(self, pms_request_id: str) -> bool:
        with self.lock:
            return pms_request_id in self.processed_pms_request_ids or any(
                job.pms_request_id == pms_request_id for job in self.jobs.values()
            )

    def mark_pms_processed(self, pms_request_id: str) -> None:
        with self.lock:
            self.processed_pms_request_ids.add(pms_request_id)

    def get_available_robots(self, kind: Optional[RobotKind] = None) -> list[Robot]:
        robots = [robot for robot in self.robots.values() if robot.available_for_new_job
                  and (robot.state != RobotState.CHARGING or not self.delivery_charging_hold(robot.id))]
        if kind:
            robots = [robot for robot in robots if robot.kind == kind]
        return robots

    def delivery_charging_hold(self, robot_id: str) -> bool:
        """Aggregate ownership that forbids charging and charging dispatch."""
        return (robot_id in self.execution_claims or robot_id in self.command_permits
                or any(r.robot_id == robot_id for r in self.active_lift_reservations())
                or any(w.robot_id == robot_id and w.status == 'waiting' and self._valid_lift_wait(w)
                       for w in self.lift_wait_requests.values())
                or any(r.robot_id == robot_id and r.phase != 'completed'
                       for r in self.cancellation_recoveries.values())
                or any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE
                       and h.status != HandoffStatus.RESOLVED for h in self.handoffs.values())
                or getattr(getattr(self, 'store', None), 'failed', False))

    def get_jobs_by_state(self, state: JobState) -> list[Job]:
        return [job for job in self.jobs.values() if job.state == state]

    def queue_job(self, job: Job, reason: str) -> Job:
        with self.lock:
            if job.id not in self.jobs:
                self.add_job(job)
            if job.state == JobState.NEW:
                job.transition_to(JobState.QUEUED, message=f"queued: {reason}", metadata={"reason": reason})
            return job

    def assign_robot(self, job_id: str, robot_id: str) -> None:
        with self.lock:
            if getattr(getattr(self, 'store', None), 'failed', False):
                raise StateError('storage unavailable; assignment is quarantined')
            job = self.jobs[job_id]
            robot = self.robots[robot_id]
            allowed, reason = robot.can_start(job.type)
            if robot.state == RobotState.CHARGING and self.delivery_charging_hold(robot_id):
                raise StateError(f'{robot.name} has unresolved charging ownership')
            if not allowed:
                raise StateError(reason or f"{robot_id} cannot start {job.type.value}")
            self.cancel_lift_waits_for_robot(robot_id, 'reassigned', 'robot received a new assignment')

            if job.state == JobState.QUEUED:
                job.transition_to(JobState.ASSIGNED, message=f"assigned to robot {robot_id}")
                job.assigned_robot_id = robot_id
            else:
                job.assign_robot(robot_id)
            robot.current_job_id = job.id
            robot.assignment_generation += 1
            robot.state = RobotState.BUSY

    def require_assignment(self, robot_id: str, job_id: str, generation: int) -> None:
        with self.lock:
            if isinstance(generation, bool) or not isinstance(generation, int):
                raise StateError("expected assignment generation must be an integer")
            if getattr(getattr(self, 'store', None), 'failed', False):
                raise StateError("storage unavailable; robot motion is quarantined")
            robot = self.robots[robot_id]
            if robot.current_job_id != job_id or robot.assignment_generation != generation:
                raise StateError("stale assignment; refresh the robot before acting")

    def create_handoff(
        self,
        *,
        job_id: str,
        team: Team,
        reason: str,
        related_robot_id: Optional[str] = None,
        related_lift_id: Optional[str] = None,
        pms_status_required: Optional[str] = None,
        update_job: bool = True,
    ) -> Handoff:
        with self.lock:
            job = self.jobs[job_id]
            # Repeated reports for the same unresolved incident update history,
            # but must not page the same team over and over.
            duplicate = next(
                (
                    item
                    for item in self.handoffs.values()
                    if item.job_id == job_id
                    and item.team == team
                    and item.reason == reason
                    and item.status in (HandoffStatus.OPEN, HandoffStatus.ACKNOWLEDGED)
                ),
                None,
            )
            if duplicate is not None:
                return duplicate

            if update_job:
                if job.state != JobState.WITH_HUMAN:
                    job.handoff_to(team, reason)
                else:
                    job.assigned_team = team
                    job.failure_reason = reason
                    job.add_event(
                        "system",
                        f"handoff opened for {team.value}: {reason}",
                        {"team": team.value, "reason": reason},
                    )

            handoff = Handoff(
                job_id=job_id,
                team=team,
                reason=reason,
                related_robot_id=related_robot_id,
                related_lift_id=related_lift_id,
                pms_status_required=pms_status_required,
            )
            self.handoffs[handoff.id] = handoff
            if update_job:
                self.cancel_lift_waits_for_job(job_id, 'human_handoff', reason)
            return handoff

    def _ensure_lift_storage(self) -> None:
        if getattr(getattr(self, 'store', None), 'failed', False):
            raise StateError('storage unavailable; lift scheduling is quarantined')

    def _notify_lift(self, lift_id: str) -> None:
        previous = self.lift_wait_events.get(lift_id)
        self.lift_wait_events[lift_id] = threading.Event()
        if previous:
            previous.set()

    def lift_wait_observation(self, lift_id: str) -> tuple[int, threading.Event]:
        with self.lock:
            return self.lift_queue_revisions.get(int(lift_id), 0), self.lift_wait_events.setdefault(lift_id, threading.Event())

    def _next_lift_revision(self, lift_id: str) -> int:
        key = int(lift_id)
        revision = self.lift_queue_revisions.get(key, 0) + 1
        self.lift_queue_revisions[key] = revision
        self._notify_lift(lift_id)
        return revision

    def _lift_wait_key(self, request: LiftWaitRequest) -> tuple[int, int]:
        priority = self.jobs[request.job_id].priority
        if not isinstance(priority, Priority):
            raise StateError(f'unsupported job priority for {request.job_id}')
        return (0 if priority == Priority.URGENT else 1, request.sequence)

    def _valid_lift_wait(self, request: LiftWaitRequest) -> bool:
        if request.status != 'waiting':
            return False
        job = self.jobs.get(request.job_id)
        robot = self.robots.get(request.robot_id)
        return bool(job and robot and isinstance(job.priority, Priority)
            and job.state in {JobState.ASSIGNED, JobState.AT_DOOR}
            and job.assigned_robot_id == request.robot_id
            and robot.current_job_id == request.job_id
            and robot.assignment_generation == request.assignment_generation
            and robot.state in {RobotState.BUSY, RobotState.MOVING}
            and self.lift_run_claims.get(request.job_id) == request.run_id)

    def _lift_event(self, request: LiftWaitRequest, action: str, **details) -> int:
        revision = self._next_lift_revision(request.lift_id)
        job = self.jobs[request.job_id]
        job.add_event('lift_queue', action.replace('_', ' '), {
            'lift_queue_event': action, 'event_id': f"lift_event_{uuid4().hex[:12]}",
            'request_id': request.id, 'lift_id': request.lift_id,
            'robot_id': request.robot_id, 'sequence': request.sequence,
            'priority': job.priority.value, 'queue_revision': revision, **details,
        })
        return revision

    def claim_lift_run(self, job_id: str, run_id: str) -> None:
        with self.lock:
            self._ensure_lift_storage()
            existing = self.lift_run_claims.get(job_id)
            if existing and existing != run_id:
                raise StateError(f'job {job_id} already has an active lift ride')
            self.lift_run_claims[job_id] = run_id

    def finish_lift_run(self, job_id: str, run_id: str) -> None:
        with self.lock:
            if self.lift_run_claims.get(job_id) != run_id:
                return
            for request in list(self.lift_wait_requests.values()):
                if request.job_id == job_id and request.run_id == run_id and request.status == 'waiting':
                    self._finish_lift_wait(request, 'invalidated', 'ride_ended', 'ride ended before lift grant')
            del self.lift_run_claims[job_id]

    def enqueue_lift_wait(self, *, lift_id: str, job_id: str, robot_id: str,
                          assignment_generation: int, pickup_floor: int,
                          destination_floor: int, run_id: str) -> LiftWaitRequest:
        with self.lock:
            self._ensure_lift_storage()
            if lift_id not in {'1', '2'} or pickup_floor == destination_floor or any(
                isinstance(floor, bool) or not isinstance(floor, int) or floor < 0 or floor > 6
                for floor in (pickup_floor, destination_floor)
            ):
                raise StateError('invalid lift wait route')
            if self.lift_run_claims.get(job_id) != run_id:
                raise StateError('lift ride run is no longer current')
            for request in self.lift_wait_requests.values():
                if request.status != 'waiting' or request.job_id != job_id:
                    continue
                if (request.robot_id, request.assignment_generation,
                    request.pickup_floor, request.destination_floor, request.run_id) == (
                    robot_id, assignment_generation, pickup_floor, destination_floor, run_id):
                    return request
                raise StateError(f'job {job_id} already has a different lift wait request')
            request = LiftWaitRequest(lift_id=lift_id, job_id=job_id, robot_id=robot_id,
                assignment_generation=assignment_generation, pickup_floor=pickup_floor,
                destination_floor=destination_floor, sequence=self.next_lift_wait_sequence,
                run_id=run_id)
            if not self._valid_lift_wait(request):
                raise StateError('lift wait requires the current valid robot assignment')
            self.next_lift_wait_sequence += 1
            self.lift_wait_requests[request.id] = request
            self._lift_event(request, 'enqueued', enqueue_priority=self.jobs[job_id].priority.value)
            return request

    def transfer_lift_wait(self, request_id: str, to_lift_id: str, reason: str, *,
                           expected_assignment: int, expected_route_revision: int,
                           eligible_lift_ids: Optional[list[str]] = None) -> LiftWaitRequest:
        with self.lock:
            request = self.lift_wait_requests[request_id]
            if to_lift_id not in {'1', '2'} or request.status != 'waiting':
                raise StateError('lift wait is not transferable')
            if request.assignment_generation != expected_assignment or request.route_revision != expected_route_revision:
                raise StateError('stale lift route observation')
            if not self._valid_lift_wait(request):
                raise StateError('lift wait assignment is no longer current')
            claim = self.execution_claims.get(request.robot_id)
            if claim and claim[:2] != (request.job_id, request.assignment_generation):
                raise StateError('lift wait execution owner changed')
            if any(item.active and item.robot_id == request.robot_id
                   for item in self.lift_reservations.values()):
                raise StateError('robot still owns an active lift reservation')
            if request.lift_id != to_lift_id:
                old_lift_id = request.lift_id
                request.previous_lift_id = old_lift_id
                request.lift_id = to_lift_id
                request.route_revision += 1
                request.reroute_reason = reason
                self._next_lift_revision(old_lift_id)
                self._lift_event(request, 'transferred', previous_lift_id=old_lift_id,
                    reason=reason, route_revision=request.route_revision)
            if eligible_lift_ids is not None:
                was_waiting_for_available = request.routing_status == 'waiting_for_available_lift'
                request.eligible_lift_ids = list(eligible_lift_ids)
                request.routing_status = ('waiting_for_lift' if eligible_lift_ids
                    else 'waiting_for_available_lift')
                if was_waiting_for_available and eligible_lift_ids:
                    self._lift_event(request, 'lift_available', eligible_lift_ids=list(eligible_lift_ids))
            return request

    def retry_lift_wait(self, request_id: str, reservation_id: str) -> LiftWaitRequest:
        with self.lock:
            request = self.lift_wait_requests[request_id]
            reservation = self.lift_reservations[reservation_id]
            if (request.status != 'granted' or request.reservation_id != reservation_id or
                reservation.active or request.job_id != reservation.job_id or
                request.run_id != reservation.run_id):
                raise StateError('lift reservation has not been safely released')
            request.status = 'waiting'
            request.reservation_id = None
            request.finished_at = None
            request.waited_s = None
            request.reason_code = None
            request.reason = None
            self._lift_event(request, 'retry_wait', previous_reservation_id=reservation_id)
            return request

    def _finish_lift_wait(self, request: LiftWaitRequest, status: str,
                          reason_code: str, reason: str) -> None:
        if request.status != 'waiting':
            return
        request.status = status
        request.finished_at = utc_now()
        request.waited_s = max(0.0, (request.finished_at - request.enqueued_at).total_seconds())
        request.reason_code, request.reason = reason_code, reason
        self._lift_event(request, 'removed', status=status, reason_code=reason_code, reason=reason)

    def cancel_lift_waits_for_job(self, job_id: str, reason_code: str, reason: str) -> None:
        with self.lock:
            for request in self.lift_wait_requests.values():
                if request.job_id == job_id and request.status == 'waiting':
                    self._finish_lift_wait(request, 'cancelled', reason_code, reason)

    def cancel_lift_waits_for_robot(self, robot_id: str, reason_code: str, reason: str) -> None:
        with self.lock:
            for request in self.lift_wait_requests.values():
                if request.robot_id == robot_id and request.status == 'waiting':
                    self._finish_lift_wait(request, 'invalidated', reason_code, reason)

    def cancel_lift_waits_for_lift(self, lift_id: str, reason_code: str, reason: str) -> None:
        with self.lock:
            for request in self.lift_wait_requests.values():
                if request.lift_id == lift_id and request.status == 'waiting':
                    self._finish_lift_wait(request, 'invalidated', reason_code, reason)

    def _prune_lift_waits(self, lift_id: str) -> None:
        for request in self.lift_wait_requests.values():
            if request.lift_id == lift_id and request.status == 'waiting' and not self._valid_lift_wait(request):
                self._finish_lift_wait(request, 'invalidated', 'stale_assignment', 'waiting assignment or ride run is no longer current')

    def _ordered_lift_waits(self, lift_id: str) -> list[LiftWaitRequest]:
        self._prune_lift_waits(lift_id)
        return sorted((request for request in self.lift_wait_requests.values()
            if request.lift_id == lift_id and request.status == 'waiting'), key=self._lift_wait_key)

    def lift_wait_projection(self, lift_id: Optional[str] = None) -> list[dict]:
        with self.lock:
            lifts = (lift_id,) if lift_id else ('1', '2')
            projection = []
            storage_failed = getattr(getattr(self, 'store', None), 'failed', False)
            for current_lift in lifts:
                owner = next((r for r in self.active_lift_reservations() if r.lift_id == current_lift), None)
                # Status remains readable after a failed checkpoint. In that
                # state, do not prune: even cleanup would require a commit.
                if storage_failed:
                    ordered = sorted((request for request in self.lift_wait_requests.values()
                        if request.lift_id == current_lift and self._valid_lift_wait(request)),
                        key=self._lift_wait_key)
                else:
                    ordered = self._ordered_lift_waits(current_lift)
                for position, request in enumerate(ordered, 1):
                    projection.append({
                        'request_id': request.id, 'lift_id': current_lift,
                        'job_id': request.job_id, 'robot_id': request.robot_id,
                        'assignment_generation': request.assignment_generation,
                        'priority': self.jobs[request.job_id].priority.value,
                        'sequence': request.sequence, 'position': position,
                        'route_revision': request.route_revision,
                        'previous_lift_id': request.previous_lift_id,
                        'reroute_reason': request.reroute_reason,
                        'routing_status': request.routing_status,
                        'eligible_lift_ids': list(request.eligible_lift_ids),
                        'enqueued_at': request.enqueued_at.isoformat(),
                        'queue_revision': self.lift_queue_revisions.get(int(current_lift), 0),
                        'blocking_reason': ('no_available_lift' if request.routing_status == 'waiting_for_available_lift'
                            else 'active_reservation' if owner else 'earlier_waiter' if position > 1 else 'awaiting_lift'),
                        'active_reservation_id': owner.id if owner else None,
                        'active_reservation_job_id': owner.job_id if owner else None,
                    })
            return projection

    def record_lift_priority_change(self, job_id: str, old_priority: Priority,
                                    before_positions: dict[str, int]) -> None:
        with self.lock:
            job = self.jobs[job_id]
            if old_priority == job.priority:
                return
            for request in self.lift_wait_requests.values():
                if request.job_id != job_id or request.status != 'waiting':
                    continue
                after = {r.id: index for index, r in enumerate(self._ordered_lift_waits(request.lift_id), 1)}
                self._lift_event(request, 'priority_changed', old_priority=old_priority.value,
                    new_priority=job.priority.value, before_position=before_positions.get(request.id),
                    after_position=after.get(request.id))

    def quarantine_restored_lift_waits(self) -> None:
        with self.lock:
            for lift_id in ('1', '2'):
                ordered = sorted((r for r in self.lift_wait_requests.values()
                    if r.lift_id == lift_id and r.status == 'waiting'), key=self._lift_wait_key)
                for position, request in enumerate(ordered, 1):
                    self._finish_lift_wait(request, 'invalidated', 'restart_quarantine',
                        f'restart quarantined lift wait at recovered position {position}')

    def reserve_lift(
        self,
        *,
        lift_id: str,
        robot_id: str,
        job_id: str,
        pickup_floor: int,
        destination_floor: int,
        wait_request_id: Optional[str] = None,
    ) -> LiftReservation:
        with self.lock:
            self._ensure_lift_storage()
            if lift_id not in {"1", "2"}:
                raise StateError("lift_id must be '1' or '2'")
            if robot_id not in self.robots:
                raise StateError(f"unknown robot {robot_id}")
            if job_id not in self.jobs:
                raise StateError(f"unknown job {job_id}")
            for label, floor in (("pickup_floor", pickup_floor), ("destination_floor", destination_floor)):
                if not isinstance(floor, int) or isinstance(floor, bool) or floor < 0 or floor > 6:
                    raise StateError(f"{label} must be an integer between 0 and 6")
            if pickup_floor == destination_floor:
                raise StateError("pickup and destination floors must differ")
            waiting = self._ordered_lift_waits(lift_id)
            if waiting and (wait_request_id is None or waiting[0].id != wait_request_id):
                raise StateError(f"lift {lift_id} has an earlier waiting request")
            if wait_request_id is not None and (not waiting or waiting[0].id != wait_request_id):
                raise StateError('lift wait request is not current queue head')
            for reservation in self.active_lift_reservations():
                if reservation.lift_id == lift_id:
                    raise StateError(f"lift {lift_id} is already reserved")
                if reservation.robot_id == robot_id:
                    raise StateError(f"robot {robot_id} is already in an active lift reservation")

            wait_owner = self.lift_wait_requests.get(wait_request_id) if wait_request_id else None
            reservation = LiftReservation(
                lift_id=lift_id,
                robot_id=robot_id,
                job_id=job_id,
                pickup_floor=pickup_floor,
                destination_floor=destination_floor,
                assignment_generation=wait_owner.assignment_generation if wait_owner else None,
                run_id=wait_owner.run_id if wait_owner else None,
            )
            self.lift_reservations[reservation.id] = reservation
            if wait_request_id is None:
                self._next_lift_revision(lift_id)
            return reservation

    def try_grant_lift_wait(self, request_id: str, observed_revision: int) -> Optional[LiftReservation]:
        with self.lock:
            self._ensure_lift_storage()
            request = self.lift_wait_requests.get(request_id)
            if not request or request.status != 'waiting':
                raise StateError('lift wait request is no longer active')
            ordered = self._ordered_lift_waits(request.lift_id)
            if self.lift_queue_revisions.get(int(request.lift_id), 0) != observed_revision:
                return None
            if self.lift_routing_holds.get(request.lift_id):
                return None
            if not ordered or ordered[0].id != request_id:
                return None
            if any(r.lift_id == request.lift_id for r in self.active_lift_reservations()):
                return None
            if not self._valid_lift_wait(request):
                self._finish_lift_wait(request, 'invalidated', 'stale_assignment', 'assignment changed before grant')
                return None
            reservation = self.reserve_lift(lift_id=request.lift_id, job_id=request.job_id,
                robot_id=request.robot_id, pickup_floor=request.pickup_floor,
                destination_floor=request.destination_floor, wait_request_id=request.id)
            request.status = 'granted'
            request.finished_at = utc_now()
            request.waited_s = max(0.0, (request.finished_at - request.enqueued_at).total_seconds())
            request.reservation_id = reservation.id
            request.reason_code = 'priority_fifo'
            request.reason = 'highest current priority; oldest original enqueue sequence within that priority'
            self._lift_event(request, 'granted', reservation_id=reservation.id,
                selection_policy=request.reason, selected_priority=self.jobs[request.job_id].priority.value)
            return reservation

    def active_lift_reservations(self) -> list[LiftReservation]:
        return [reservation for reservation in self.lift_reservations.values() if reservation.active]

    def release_lift_reservation(self, reservation_id: str, *, expected_job_id: str | None = None,
                                 expected_generation: int | None = None,
                                 expected_run_id: str | None = None) -> None:
        with self.lock:
            self._ensure_lift_storage()
            reservation = self.lift_reservations[reservation_id]
            if expected_job_id is not None and reservation.job_id != expected_job_id:
                raise StateError('lift reservation job owner changed')
            if expected_generation is not None and reservation.assignment_generation != expected_generation:
                raise StateError('lift reservation assignment generation changed')
            if expected_run_id is not None and reservation.run_id != expected_run_id:
                raise StateError('lift reservation run owner changed')
            if not reservation.active:
                return
            reservation.transition_to(LiftReservationState.RELEASED)
            request = next((r for r in self.lift_wait_requests.values() if r.reservation_id == reservation_id), None)
            if request:
                self._lift_event(request, 'reservation_released', reservation_id=reservation_id)
            else:
                self._next_lift_revision(reservation.lift_id)

    def validate_invariants(self) -> list[str]:
        with self.lock:
            errors: list[str] = []
            errors.extend(self._validate_robot_jobs())
            errors.extend(self._validate_jobs())
            errors.extend(self._validate_dispatch_sequences())
            errors.extend(self._validate_lift_reservations())
            errors.extend(self._validate_lift_waits())
            errors.extend(self._validate_cancellation_recoveries())
            errors.extend(self._validate_pms_uniqueness())
            return errors

    def assert_valid(self) -> None:
        errors = self.validate_invariants()
        if errors:
            raise StateInvariantError("; ".join(errors))

    def _validate_robot_jobs(self) -> Iterable[str]:
        seen_jobs: dict[str, str] = {}
        for robot in self.robots.values():
            if robot.kind == RobotKind.DELIVERY and robot.state == RobotState.CHARGING:
                if (robot.current_job_id or robot.laden or robot.current_level != 1
                        or robot.active_map_level != 1 or robot.nearest_waypoint != 'DOCK'
                        or robot.battery_pct >= 100 or robot.id in self.execution_claims
                        or robot.id in self.command_permits
                        or any(r.robot_id == robot.id for r in self.active_lift_reservations())
                        or any(w.robot_id == robot.id and w.status == 'waiting' and self._valid_lift_wait(w)
                               for w in self.lift_wait_requests.values())
                        or any(r.robot_id == robot.id and r.phase != 'completed'
                               for r in self.cancellation_recoveries.values())
                        or any(h.related_robot_id == robot.id and h.team == Team.MAINTENANCE
                               and h.status != HandoffStatus.RESOLVED for h in self.handoffs.values())):
                    yield f'robot {robot.id} has invalid charging ownership or location'
            if not robot.current_job_id:
                continue
            if robot.state == RobotState.AVAILABLE:
                yield f"robot {robot.id} is available while assigned to {robot.current_job_id}"
            if robot.current_job_id not in self.jobs:
                yield f"robot {robot.id} references missing job {robot.current_job_id}"
                continue
            if robot.current_job_id in seen_jobs:
                yield f"job {robot.current_job_id} is assigned to robots {seen_jobs[robot.current_job_id]} and {robot.id}"
            seen_jobs[robot.current_job_id] = robot.id

    def _validate_dispatch_sequences(self) -> Iterable[str]:
        sequences = [job.dispatch_sequence for job in self.jobs.values()]
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 1
               for value in sequences) or len(sequences) != len(set(sequences)):
            yield 'invalid or duplicate job dispatch sequence'
        if (isinstance(self.next_dispatch_sequence, bool) or
            not isinstance(self.next_dispatch_sequence, int) or
            self.next_dispatch_sequence <= max((value for value in sequences if isinstance(value, int)), default=0)):
            yield 'invalid next dispatch sequence'

    def _validate_jobs(self) -> Iterable[str]:
        open_handoffs_by_job = {
            handoff.job_id
            for handoff in self.handoffs.values()
            if handoff.status in (HandoffStatus.OPEN, HandoffStatus.ACKNOWLEDGED)
        }
        for job in self.jobs.values():
            if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY):
                if not job.room:
                    yield f"delivery job {job.id} is missing room"
                else:
                    try:
                        parse_room(job.room)
                    except RoomValidationError as exc:
                        yield f"delivery job {job.id} has invalid room: {exc}"

            if job.type == JobType.LOGISTICS_RUN and job.room:
                yield f"logistics job {job.id} must not have a guest room"

            if job.state == JobState.ASSIGNED and not job.assigned_robot_id:
                yield f"assigned job {job.id} has no robot"
            if job.state in {JobState.ASSIGNED, JobState.AT_DOOR} and job.assigned_robot_id:
                robot = self.robots.get(job.assigned_robot_id)
                if robot is None:
                    yield f"job {job.id} references missing robot {job.assigned_robot_id}"
                elif robot.current_job_id != job.id:
                    yield f"job {job.id} is assigned to {robot.id}, but the robot owns {robot.current_job_id}"

            if job.state == JobState.WITH_HUMAN and not job.assigned_team and job.id not in open_handoffs_by_job:
                yield f"with_human job {job.id} has no team or open handoff"

            if job.state == JobState.DONE and job.id in open_handoffs_by_job:
                guest_handoff_open = any(
                    handoff.job_id == job.id
                    and handoff.team != Team.MAINTENANCE
                    and handoff.status in (HandoffStatus.OPEN, HandoffStatus.ACKNOWLEDGED)
                    for handoff in self.handoffs.values()
                )
                if guest_handoff_open:
                    yield f"completed job {job.id} has an open handoff"

    def _validate_lift_reservations(self) -> Iterable[str]:
        lift_ids: dict[str, str] = {}
        robot_ids: dict[str, str] = {}
        for reservation in self.active_lift_reservations():
            if reservation.lift_id in lift_ids:
                yield f"lift {reservation.lift_id} has multiple active reservations"
            lift_ids[reservation.lift_id] = reservation.id

            if reservation.robot_id in robot_ids:
                yield f"robot {reservation.robot_id} has multiple active lift reservations"
            robot_ids[reservation.robot_id] = reservation.id

            if reservation.robot_id not in self.robots:
                yield f"reservation {reservation.id} references missing robot {reservation.robot_id}"
            if reservation.job_id not in self.jobs:
                yield f"reservation {reservation.id} references missing job {reservation.job_id}"

    def _validate_lift_waits(self) -> Iterable[str]:
        sequences = set()
        active = self.active_lift_reservations()
        for request_id, request in self.lift_wait_requests.items():
            if request.id != request_id or not isinstance(request.sequence, int) or isinstance(request.sequence, bool) or request.sequence < 1:
                yield f'invalid lift wait identity or sequence for {request_id}'
            if request.sequence in sequences:
                yield f'duplicate lift wait sequence {request.sequence}'
            sequences.add(request.sequence)
            if request.lift_id not in {'1', '2'} or request.status not in {'waiting', 'granted', 'cancelled', 'invalidated'}:
                yield f'invalid lift wait route or status for {request_id}'
            if request.job_id not in self.jobs or request.robot_id not in self.robots:
                yield f'lift wait {request_id} references missing job or robot'
            elif not isinstance(self.jobs[request.job_id].priority, Priority):
                yield f'unsupported priority for job {request.job_id}'
            if request.status == 'waiting':
                if not self._valid_lift_wait(request):
                    yield f'lift wait {request_id} has stale assignment or run'
                if any(r.robot_id == request.robot_id for r in active):
                    yield f'lift wait {request_id} overlaps active reservation for robot {request.robot_id}'
            if request.status == 'granted' and not request.reservation_id:
                yield f'granted lift wait {request_id} has no reservation'
        if not isinstance(self.next_lift_wait_sequence, int) or isinstance(self.next_lift_wait_sequence, bool) or self.next_lift_wait_sequence <= max(sequences, default=0):
            yield 'next lift wait sequence is not greater than existing sequences'
        for lift_id, revision in self.lift_queue_revisions.items():
            if lift_id not in {1, 2} or not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                yield f'invalid lift queue revision for {lift_id}'

    def _validate_pms_uniqueness(self) -> Iterable[str]:
        seen: dict[str, str] = {}
        for job in self.jobs.values():
            if not job.pms_request_id:
                continue
            if job.pms_request_id in seen:
                yield f"PMS request {job.pms_request_id} created multiple jobs"
            seen[job.pms_request_id] = job.id

    def _validate_cancellation_recoveries(self) -> Iterable[str]:
        active_robots = set()
        for recovery_id, recovery in self.cancellation_recoveries.items():
            if recovery.id != recovery_id or recovery.phase not in RECOVERY_PHASES or recovery.cargo_state not in CARGO_STATES:
                yield f'invalid cancellation recovery {recovery_id}'
                continue
            original = self.jobs.get(recovery.original_job_id)
            robot = self.robots.get(recovery.robot_id)
            if not original or not robot or original.cancellation_recovery_id != recovery_id or original.cancelled_at is None:
                yield f'cancellation recovery {recovery_id} has invalid original or robot'
                continue
            if recovery.phase != 'completed':
                if robot.id in active_robots:
                    yield f'robot {robot.id} has multiple unfinished cancellation recoveries'
                active_robots.add(robot.id)
                if robot.state == RobotState.AVAILABLE or (recovery.cargo_state in {'loaded', 'unknown'} and robot.current_job_id is None):
                    yield f'robot {robot.id} was released before recovery completed'
            if recovery.recovery_job_id:
                child = self.jobs.get(recovery.recovery_job_id)
                if not child or child.type != JobType.CANCELLATION_RECOVERY or child.priority != Priority.NORMAL or child.parent_job_id != original.id or child.pms_request_id:
                    yield f'cancellation recovery {recovery_id} has invalid child job'
            if recovery.target_level is not None and (not isinstance(recovery.target_level, int) or isinstance(recovery.target_level, bool) or not 1 <= recovery.target_level <= 7):
                yield f'cancellation recovery {recovery_id} has invalid target level'
