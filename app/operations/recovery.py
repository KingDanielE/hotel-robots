"""Graceful cancellation and separately owned physical robot recovery."""

import threading

from app.domain.building import logistics_point_available, robot_level_has_manual_door
from app.domain.constants import JobSource, JobState, JobType, Priority, RobotKind, RobotState, Team
from app.domain.jobs import Job, utc_now
from app.domain.recovery import CancellationRecovery
from app.domain.state import StateError
from app.lifts import LiftUnavailable
from app.robots.models import RobotRuntimeState


FAULT_STATES = {RobotRuntimeState.STUCK, RobotRuntimeState.OFFLINE,
                RobotRuntimeState.LOST, RobotRuntimeState.BLOCKED}


class CancellationRecoveryController:
    def __init__(self, operations):
        self.operations = operations

    @property
    def state(self):
        return self.operations.state

    def projection(self, recovery: CancellationRecovery) -> dict:
        robot = self.state.robots[recovery.robot_id]
        job_id = recovery.recovery_job_id or recovery.original_job_id
        wait = next((item for item in self.state.lift_wait_projection()
                     if item['job_id'] == job_id), None)
        return {
            'recovery_id': recovery.id, 'robot_id': recovery.robot_id,
            'original_job_id': recovery.original_job_id,
            'recovery_job_id': recovery.recovery_job_id,
            'current_job_id': robot.current_job_id,
            'current_assignment_generation': robot.assignment_generation,
            'phase': recovery.phase, 'revision': recovery.revision,
            'target_point': recovery.target_point, 'target_level': recovery.target_level,
            'target_reason': recovery.target_reason,
            'cargo_state': recovery.cargo_state,
            'cargo_confirmation_required': recovery.cargo_confirmation_required,
            'manual_reason': recovery.failure_reason, 'lift_wait': wait,
        }

    def for_job(self, job_id: str):
        job = self.state.jobs.get(job_id)
        if not job:
            return None
        recovery_id = job.cancellation_recovery_id
        if not recovery_id and job.type == JobType.CANCELLATION_RECOVERY:
            parent = self.state.jobs.get(job.parent_job_id)
            recovery_id = parent.cancellation_recovery_id if parent else None
        recovery = self.state.cancellation_recoveries.get(recovery_id)
        return self.projection(recovery) if recovery else None

    def for_robot(self, robot_id: str):
        recovery = next((item for item in self.state.cancellation_recoveries.values()
                         if item.robot_id == robot_id and item.phase != 'completed'), None)
        return self.projection(recovery) if recovery else None

    def request(self, job_id: str, reason: str, requested_by: str = 'staff') -> dict:
        ops = self.operations
        watch_record = None
        with ops.lock:
            self.state._ensure_lift_storage()
            job = ops.jobs.cancel_job(job_id, reason, requested_by=requested_by)
            recovery = self.state.cancellation_recoveries.get(job.cancellation_recovery_id)
            if not recovery:
                return {'job': ops.jobs.job_to_dict(job), 'recovery': None}
            if recovery.revision == 0:
                simulator = ops.robot_service.get(recovery.robot_id)
                physical = simulator.robot_status()
                domain = self.state.robots[recovery.robot_id]
                if domain.laden == physical.laden:
                    recovery.cargo_state = 'loaded' if physical.laden else 'empty'
                else:
                    recovery.cargo_state = 'unknown'
                recovery.cargo_confirmation_required = recovery.cargo_state != 'empty'
                record = ops._workflows.get(job.id)
                if record and record.thread and record.thread.is_alive():
                    record.graceful_cancel(reason)
                    watch_record = record
                    recovery.stabilizing_run_id = record.run_id
                    recovery.transition('stabilizing')
                    self.state.recovery_event(recovery, 'stabilization_started')
                elif self.state.execution_claims.get(recovery.robot_id):
                    recovery.transition('stabilizing')
                    self.state.recovery_event(recovery, 'stabilization_started')
                else:
                    recovery.transition('ready_to_start')
                if recovery.cargo_confirmation_required:
                    goods = job.load_description or job.item_text or 'unspecified goods'
                    origin = (f' from {recovery.origin_point} on level {recovery.origin_level}'
                        if recovery.origin_point and recovery.origin_level else '')
                    handoff = self.state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING,
                        reason=f'recover cancelled goods ({goods}){origin}: {reason}',
                        related_robot_id=recovery.robot_id, update_job=False)
                    recovery.housekeeping_handoff_id = handoff.id
                recovery.maintenance_handoff_ids = [h.id for h in self.state.handoffs.values()
                    if h.related_robot_id == recovery.robot_id and h.job_id == job.id and
                    h.team == Team.MAINTENANCE and h.status.value != 'resolved']
                self.state.recovery_event(recovery, 'cancellation_requested', reason=reason)
                if ops.pms_poller and job.pms_request_id:
                    ops.pms_poller.queue_job_status(job)
            response = {'job': ops.jobs.job_to_dict(job), 'recovery': self.projection(recovery)}
        if watch_record:
            threading.Thread(target=ops._await_recovery_worker, args=(watch_record,),
                name=f'cancel-supervisor-{recovery.id}', daemon=True).start()
        self.supervise(recovery.id)
        with ops.lock:
            response['recovery'] = self.projection(recovery)
        return response

    def _manual(self, recovery: CancellationRecovery, reason: str) -> None:
        if recovery.phase in {'completed', 'restart_quarantined'}:
            return
        automatic_travel = recovery.phase in {'returning', 'waiting_for_lift', 'riding'}
        recovery.failure_reason = reason
        recovery.transition('manual_required')
        if automatic_travel:
            self.state.recovery_event(recovery, 'automatic_recovery_aborted', reason=reason)
        self.state.cancel_lift_waits_for_job(recovery.recovery_job_id or recovery.original_job_id,
            'recovery_manual', reason)
        if recovery.recovery_job_id:
            child = self.state.jobs[recovery.recovery_job_id]
            if child.state in {JobState.ASSIGNED, JobState.AT_DOOR}:
                child.fail(f'recovery stopped: {reason}')
        for handoff in self.state.handoffs.values():
            if (handoff.job_id in {recovery.original_job_id, recovery.recovery_job_id} and
                handoff.related_robot_id == recovery.robot_id and handoff.team == Team.MAINTENANCE and
                handoff.status.value != 'resolved' and handoff.id not in recovery.maintenance_handoff_ids):
                recovery.maintenance_handoff_ids.append(handoff.id)
        if not recovery.maintenance_handoff_ids:
            handoff = self.state.create_handoff(job_id=recovery.original_job_id,
                team=Team.MAINTENANCE, reason=f'cancelled robot requires recovery: {reason}',
                related_robot_id=recovery.robot_id, update_job=False)
            recovery.maintenance_handoff_ids.append(handoff.id)
        self.state.recovery_event(recovery, 'manual_recovery_required', reason=reason)

    def _target(self, recovery, status):
        robot = self.state.robots[recovery.robot_id]
        if robot.kind == RobotKind.DELIVERY or recovery.cargo_state == 'empty':
            return 1, 'DOCK', 'delivery dock' if robot.kind == RobotKind.DELIVERY else 'empty logistics dock'
        level, point = recovery.origin_level, recovery.origin_point
        if (isinstance(level, int) and not isinstance(level, bool) and 1 <= level <= 7
            and point and point != 'LIFT' and logistics_point_available(point, level)
            and not robot_level_has_manual_door(level)):
            if level == status.level:
                return level, point, 'recorded loading origin'
            return level, point, 'recorded loading origin'
        else:
            fallback_reason = 'invalid loading origin'
        fallback = 'DOCK' if status.level == 1 else 'SERVICE_ROOM'
        if (not status.busy and not status.inside_lift and
            logistics_point_available(fallback, status.level)):
            return status.level, fallback, f'{fallback_reason}; same-level service fallback'
        raise StateError('loading origin invalid and no safe same-level fallback')

    def supervise(self, recovery_id: str | None = None) -> None:
        ops = self.operations
        start_recovery = False
        with ops.lock:
            recoveries = ([self.state.cancellation_recoveries[recovery_id]] if recovery_id else
                          list(self.state.cancellation_recoveries.values()))
            for recovery in recoveries:
                if recovery.phase in {'completed', 'manual_required', 'restart_quarantined',
                                      'returning', 'waiting_for_lift', 'riding', 'awaiting_cargo'}:
                    continue
                robot = self.state.robots[recovery.robot_id]
                simulator = ops.robot_service.get(recovery.robot_id)
                status = simulator.robot_status()
                original_record = ops._workflows.get(recovery.original_job_id)
                child_record = ops._workflows.get(recovery.recovery_job_id) if recovery.recovery_job_id else None
                if ((original_record and original_record.thread and original_record.thread.is_alive()) or
                    (child_record and child_record.thread and child_record.thread.is_alive()) or
                    recovery.robot_id in self.state.execution_claims or
                    recovery.robot_id in self.state.command_permits):
                    continue
                if status.state in FAULT_STATES or robot.state in {RobotState.STUCK, RobotState.OFFLINE,
                    RobotState.LOST, RobotState.BLOCKED}:
                    self._manual(recovery, 'robot fault or untrusted localization')
                    continue
                if (status.inside_lift or simulator.crossing_uncertain or status.busy or
                    any(r.robot_id == recovery.robot_id for r in self.state.active_lift_reservations())):
                    self._manual(recovery, 'robot position, movement, or lift occupancy is not clear')
                    continue
                if recovery.phase in {'requested', 'stabilizing'}:
                    recovery.transition('ready_to_start')
                    self.state.recovery_event(recovery, 'original_execution_stopped')
                if recovery.phase == 'ready_to_release':
                    self._release_empty(recovery)
                    continue
                if recovery.phase != 'ready_to_start':
                    continue
                try:
                    target_level, target_point, target_reason = self._target(recovery, status)
                except (StateError, ValueError) as exc:
                    self._manual(recovery, str(exc))
                    continue
                recovery.target_level, recovery.target_point = target_level, target_point
                recovery.target_reason = target_reason
                self.state.recovery_event(recovery, 'recovery_target_selected', reason=target_reason)
                if 'same-level service fallback' in target_reason and not recovery.maintenance_handoff_ids:
                    handoff = self.state.create_handoff(job_id=recovery.original_job_id,
                        team=Team.MAINTENANCE, reason=target_reason,
                        related_robot_id=recovery.robot_id, update_job=False)
                    recovery.maintenance_handoff_ids.append(handoff.id)
                already_there = (status.level == target_level and
                    (status.point == target_point or status.nearest_waypoint == target_point))
                if recovery.cargo_state == 'empty' and already_there:
                    recovery.transition('ready_to_release')
                    self._release_empty(recovery)
                    continue
                if not recovery.recovery_job_id:
                    if robot.current_job_id != recovery.original_job_id or robot.assignment_generation != recovery.original_assignment_generation:
                        self._manual(recovery, 'original assignment changed before recovery transfer')
                        continue
                    child = Job(type=JobType.CANCELLATION_RECOVERY, source=JobSource.CHAT,
                        item_text='Recover cancelled robot and cargo', parent_job_id=recovery.original_job_id,
                        priority=Priority.NORMAL, destination_point=target_point,
                        destination_level=target_level)
                    child.cancellation_recovery_id = recovery.id
                    self.state.add_job(child)
                    child.assign_robot(robot.id)
                    robot.current_job_id = child.id
                    robot.assignment_generation += 1
                    robot.state = RobotState.BUSY
                    simulator.current_job_id = child.id  # Transfer in one checkpoint; preserve cargo.
                    recovery.recovery_job_id = child.id
                    recovery.recovery_assignment_generation = robot.assignment_generation
                    self.state.recovery_event(recovery, 'recovery_assignment_created')
                if already_there:
                    recovery.transition('awaiting_cargo' if recovery.cargo_confirmation_required else 'ready_to_release')
                    self.state.recovery_event(recovery, 'recovery_arrived')
                else:
                    recovery.transition('returning')
                    self.state.recovery_event(recovery, 'recovery_started')
                    start_recovery = True
            self.state.assert_valid()
        if start_recovery:
            ops._start_assigned_workflows()

    def _release_empty(self, recovery):
        ops = self.operations
        robot = self.state.robots[recovery.robot_id]
        simulator = ops.robot_service.get(robot.id)
        if recovery.cargo_state != 'empty' or simulator.robot_status().laden:
            self._manual(recovery, 'cargo was not verified empty')
            return
        job_id = recovery.recovery_job_id or recovery.original_job_id
        if recovery.recovery_job_id:
            child = self.state.jobs[job_id]
            if child.state == JobState.ASSIGNED:
                child.transition_to(JobState.AT_DOOR, message='empty robot reached recovery target')
            child.transition_to(JobState.DONE, message='empty cancellation recovery completed')
        if ops.dispatch.release_robot(job_id, unloaded=True) is None:
            self._manual(recovery, 'robot could not be released after empty return')
            return
        recovery.cargo_state = 'reconciled'
        recovery.transition('completed')
        self.state.recovery_event(recovery, 'robot_released')
        ops.dispatch.promote_queued_jobs()

    def confirm(self, recovery_id: str, robot_id: str, expected_job_id: str,
                expected_generation: int, confirmed_by: str, note: str) -> dict:
        ops = self.operations
        with ops.lock:
            recovery = self.state.cancellation_recoveries.get(recovery_id)
            if not recovery or recovery.robot_id != robot_id or recovery.phase not in {
                'awaiting_cargo', 'manual_required', 'restart_quarantined', 'ready_to_release',
            }:
                raise StateError('recovery identity or phase is no longer current')
            if not confirmed_by.strip() or not note.strip():
                raise StateError('staff name and recovery note are required')
            self.state.require_assignment(robot_id, expected_job_id, expected_generation)
            if expected_job_id != (recovery.recovery_job_id or recovery.original_job_id):
                raise StateError('recovery assignment does not match current job')
            if any(w.robot_id == robot_id and w.thread and w.thread.is_alive()
                   for w in ops._workflows.values()):
                raise StateError('wait for recovery movement to stop before confirmation')
            if robot_id in self.state.execution_claims or robot_id in self.state.command_permits:
                raise StateError('robot still has an active command owner')
            simulator = ops.robot_service.get(robot_id)
            status = simulator.robot_status()
            if (status.inside_lift or simulator.crossing_uncertain or status.busy or
                (status.state in FAULT_STATES and recovery.phase not in {'manual_required', 'restart_quarantined'}) or
                any(r.robot_id == robot_id for r in self.state.active_lift_reservations()) or
                any(w.robot_id == robot_id and w.status == 'waiting'
                    for w in self.state.lift_wait_requests.values())):
                raise StateError('robot must be stable outside the lift with no active movement or reservation')
            if recovery.phase in {'awaiting_cargo', 'ready_to_release'}:
                if status.level != recovery.target_level or (
                    status.point != recovery.target_point and status.nearest_waypoint != recovery.target_point):
                    raise StateError('robot is not at the verified recovery target')
                if self.state.robots[robot_id].kind == RobotKind.DELIVERY and status.active_map_level != status.level:
                    raise StateError('delivery map does not match physical recovery level')
            linked = set(recovery.maintenance_handoff_ids)
            if any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE and
                   h.status.value != 'resolved' and h.id not in linked
                   for h in self.state.handoffs.values()):
                raise StateError('unrelated maintenance work remains open for this robot')
            recovery.confirmed_by = confirmed_by
            recovery.confirmed_at = utc_now()
            recovery.confirmation_note = note
            from app.robots.delivery import DeliveryRobotSimulator
            if isinstance(simulator, DeliveryRobotSimulator):
                simulator.clear_recovered_motion_intent()
            simulator.clear_job(unloaded=True)
            simulator.set_available()
            domain = self.state.robots[robot_id]
            domain.laden = False
            for handoff_id in [recovery.housekeeping_handoff_id, *recovery.maintenance_handoff_ids]:
                handoff = self.state.handoffs.get(handoff_id)
                if handoff and handoff.status.value != 'resolved':
                    handoff.resolve()
            if recovery.recovery_job_id:
                child = self.state.jobs[recovery.recovery_job_id]
                if child.state == JobState.ASSIGNED:
                    child.transition_to(JobState.AT_DOOR, message='recovery location confirmed')
                if child.state == JobState.AT_DOOR:
                    child.transition_to(JobState.DONE, message='cancelled cargo reconciled')
            domain.current_job_id = None
            domain.state = RobotState.AVAILABLE
            recovery.cargo_state = 'reconciled'
            self.state.recovery_event(recovery, 'cargo_reconciled', confirmed_by=confirmed_by, note=note)
            recovery.transition('completed')
            self.state.recovery_event(recovery, 'robot_released')
            ops._sync_robot_from_simulator(robot_id)
            ops._reconcile_delivery_charging(robot_id)
            ops.dispatch.promote_queued_jobs()
            self.state.assert_valid()
            return {'action': 'robot_recovered', 'robot': ops._robot_record(robot_id),
                'recovery': self.projection(recovery)}
