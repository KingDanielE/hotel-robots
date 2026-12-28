"""Live dashboard snapshots and validated operations controls."""

from __future__ import annotations

import threading
import time
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from app.dispatch import DispatchEngine, DispatchResult
from app.domain.building import lift_floor_from_level
from app.domain.constants import JobState, JobType, RobotKind, RobotState, Team
from app.domain.jobs import utc_now
from app.domain.rooms import parse_room
from app.domain.state import SystemState
from app.jobs import JobService
from app.lifts.client import (
    FLAG_DOOR_OBSTRUCTED,
    FLAG_INSPECTION,
    FLAG_OUT_OF_SERVICE,
    FLAG_OVERLOAD,
    LiftClient,
    LiftSnapshot,
)
from app.operations.audit import OperationAuditLog
from app.operations.workflows import WorkflowRecord
from app.operations.execution import ExecutionController
from app.operations.recovery import CancellationRecoveryController
from app.orchestrator import LiftRideOrchestrator, LiftRideRequest
from app.pms.mock_service import MockPmsService
from app.pms.poller import PmsPoller
from app.robots.models import RobotRuntimeState
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.service import RobotService


class OperationsError(ValueError):
    """Raised when an operator action is invalid or cannot be verified."""


class GracefulCancellation(OperationsError):
    """The service stopped after its already accepted movement stabilized."""


_RUNTIME_TO_DOMAIN = {
    RobotRuntimeState.IDLE: RobotState.AVAILABLE,
    RobotRuntimeState.MOVING: RobotState.MOVING,
    RobotRuntimeState.BLOCKED: RobotState.BLOCKED,
    RobotRuntimeState.CHARGING: RobotState.CHARGING,
    RobotRuntimeState.RELOCALIZING: RobotState.BUSY,
    RobotRuntimeState.LOST: RobotState.LOST,
    RobotRuntimeState.OFFLINE: RobotState.OFFLINE,
    RobotRuntimeState.STUCK: RobotState.STUCK,
    RobotRuntimeState.HOLDING: RobotState.BUSY,
}

_FAULT_TO_DOMAIN = {
    "stuck": RobotState.STUCK,
    "offline": RobotState.OFFLINE,
}


class OperationsService(ExecutionController):
    def __init__(
        self,
        state: SystemState,
        robot_service: RobotService,
        dispatch: DispatchEngine,
        lift_clients: dict[str, LiftClient],
        audit_log: OperationAuditLog,
        *,
        lock: Optional[threading.RLock] = None,
        pms_service: Optional[MockPmsService] = None,
        pms_poller: Optional[PmsPoller] = None,
        lift_orchestrator: Optional[LiftRideOrchestrator] = None,
    ) -> None:
        self.state = state
        self.robot_service = robot_service
        self.dispatch = dispatch
        self.lift_clients = dict(lift_clients)
        self.audit_log = audit_log
        self.jobs = JobService(state)
        self.lock = lock or threading.RLock()
        self.simulated_time_s = 0.0
        self.pms_service = pms_service
        self.pms_poller = pms_poller
        self.lift_orchestrator = lift_orchestrator
        if lift_orchestrator and lift_orchestrator.automatic_fallback:
            from app.operations.lift_routing import LiftRoutingCoordinator
            lift_orchestrator.routing = LiftRoutingCoordinator(lift_orchestrator)
        self._at_door_since_s: dict[str, float] = {}
        self.last_pms_report: Optional[dict] = None
        self._workflows: dict[str, WorkflowRecord] = {}
        self._workflow_lock = self.lock
        self._advance_lock = threading.Lock()
        self._closed = threading.Event()
        self._snapshot_sequence = 0
        self.recovery = CancellationRecoveryController(self)
        self._init_execution()

    def snapshot(self) -> dict:
        with self.lock:
            self._snapshot_sequence += 1
            snapshot_sequence = self._snapshot_sequence
            captured_at = utc_now().isoformat()
            lift_wait_queue = self.state.lift_wait_projection()
            waiting_by_job = {item['job_id']: item for item in lift_wait_queue}
            waiting_by_robot = {item['robot_id']: item for item in lift_wait_queue}
            robots = [self._robot_record(robot_id) for robot_id in self.robot_service.robots]
            for robot in robots:
                robot['lift_wait'] = waiting_by_robot.get(robot['robot_id'])
                robot['recovery'] = self.recovery.for_robot(robot['robot_id'])
            jobs = self.jobs.summarize_jobs()
            for job in jobs:
                workflow = self._workflows.get(job["job_id"])
                job["workflow"] = workflow.to_dict() if workflow else None
                job['lift_wait'] = waiting_by_job.get(job['job_id'])
                job['recovery'] = self.recovery.for_job(job['job_id'])
            handoffs = [
                self.jobs.handoff_to_dict(handoff)
                for handoff in sorted(self.state.handoffs.values(), key=lambda item: item.created_at)
            ]
            reservations = [self._reservation_to_dict(item) for item in self.state.lift_reservations.values()]
            invariant_errors = self.state.validate_invariants()
            simulated_time_s = self.simulated_time_s
            workflows = [record.to_dict() for record in self._workflows.values()]
            recoveries = [self.recovery.projection(item)
                for item in self.state.cancellation_recoveries.values()]
            pms_status = {
                "enabled": self.pms_poller is not None,
                "clock_minutes": int(self.pms_time_s // 60) if self.pms_poller else None,
                "cursor": self.pms_poller.cursor if self.pms_poller else None,
                "pending_statuses": len(self.pms_poller.pending_statuses) if self.pms_poller else 0,
                "last_poll": self.last_pms_report,
            }

        lifts = self._lift_records(reservations)
        for lift in lifts:
            lift['lift_wait_queue'] = [item for item in lift_wait_queue if item['lift_id'] == lift['lift_id']]
            lift['routing_health'] = self.state.lift_health.get(lift['lift_id'])
            lift['routing_hold'] = self.state.lift_routing_holds.get(lift['lift_id'])
            lift['incident'] = self.state.lift_incidents.get(lift['lift_id'])
        failures = self._failure_records(robots, lifts, jobs)
        if self.scheduler_error:
            failures.append({"id": "operations:execution", "source": "execution", "severity": "critical",
                "reason": self.scheduler_error, "robot_id": None, "job_id": None, "lift_id": None, "timestamp": None})
        if pms_status["last_poll"] and pms_status["last_poll"].get("errors"):
            failures.append(
                {
                    "id": "pms:poll",
                    "source": "pms",
                    "severity": "warning",
                    "reason": "; ".join(pms_status["last_poll"]["errors"]),
                    "robot_id": None,
                    "job_id": None,
                    "lift_id": None,
                    "timestamp": None,
                }
            )
        open_jobs = [job for job in jobs if job["state"] not in {JobState.DONE.value, JobState.FAILED.value}]
        open_handoffs = [handoff for handoff in handoffs if handoff["status"] != "resolved"]
        return {
            "generated_at": captured_at,
            "completed_at": utc_now().isoformat(),
            "snapshot_sequence": snapshot_sequence,
            "instance_id": self.instance_id,
            "sampling": "domain captured first; lift observations sampled independently",
            "simulated_time_s": simulated_time_s,
            "execution": self.execution_settings(),
            "health": {
                "status": "degraded" if invariant_errors or failures else "healthy",
                "invariant_errors": invariant_errors,
                "reachable_lifts": sum(1 for lift in lifts if lift["reachable"]),
                "total_lifts": len(lifts),
            },
            "counts": {
                "robots": len(robots),
                "open_jobs": len(open_jobs),
                "open_handoffs": len(open_handoffs),
                "failures": len(failures),
            },
            "robots": robots,
            "lifts": lifts,
            "jobs": jobs,
            "handoffs": handoffs,
            "failures": failures,
            "lift_reservations": reservations,
            "lift_wait_queue": lift_wait_queue,
            "cancellation_recoveries": recoveries,
            "pms": pms_status,
            "workflows": workflows,
        }

    def confirm_logistics_loaded(self, job_id: str) -> dict:
        event = self.audit_log.start(
            action="confirm_logistics_loaded",
            target_type="job",
            target_id=job_id,
        )
        before = None
        try:
            with self.lock:
                job = self.jobs.get_job(job_id)
                before = self.jobs.job_to_dict(job)
                if job.type != JobType.LOGISTICS_RUN:
                    raise OperationsError("only logistics jobs have a loading acknowledgement")
                record = self._workflows.get(job_id)
                if job.state != JobState.ASSIGNED or record is None or record.cancel_event.is_set() or record.phase != "awaiting_load" or record.status != "active":
                    raise OperationsError(f"job {job_id} is not awaiting a load acknowledgement")
                simulator = self.robot_service.get(record.robot_id)
                simulator.assign_job(job.id, laden=True)
                self._sync_robot_from_simulator(record.robot_id)
                if job.cargo_origin_point is None:
                    job.cargo_origin_point = job.origin_point
                    job.cargo_origin_level = simulator.robot_status().level
                job.add_event("staff", "cart loaded", {"completion": "cart_loaded",
                    "origin_point": job.cargo_origin_point,
                    "origin_level": job.cargo_origin_level})
                record.set_phase("loaded")
                record.loaded_event.set()
                after = self.jobs.job_to_dict(job)
                result = {"action": "logistics_loaded", "job": after, "workflow": record.to_dict()}
                self.state.assert_valid()
            event.succeed(before=before, after=after, result=result)
            return result
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, (OperationsError, ValueError, KeyError)):
                raise OperationsError(str(exc)) from exc
            raise

    def complete_job(self, job_id: str, completion: str) -> dict:
        event = self.audit_log.start(
            action="complete_job",
            target_type="job",
            target_id=job_id,
            arguments={"completion": completion},
        )
        before = None
        try:
            with self.lock:
                before = self.jobs.summarize_job(job_id)
                record = self._workflows.get(job_id)
                if record and record.thread and record.thread.is_alive() and self.state.jobs[job_id].state == JobState.AT_DOOR:
                    raise OperationsError('robot workflow is still active; wait for it to settle')
                was_human = self.state.jobs[job_id].state == JobState.WITH_HUMAN
                job = self.jobs.complete_job(job_id, completion=completion)
                released_robot_id = None if was_human else self.dispatch.release_robot(job_id, unloaded=True)
                return_job_id = None
                if released_robot_id and self.completion_mode == "return_to_dock":
                    return_job_id = self._create_dock_return(released_robot_id, job)
                promoted = self.dispatch.promote_queued_jobs()
                self._at_door_since_s.pop(job_id, None)
                pms_report = self._report_pms_job(job_id)
                self.state.assert_valid()
                after = self.jobs.job_to_dict(job)
                result = {
                    "action": "job_completed",
                    "job": after,
                    "released_robot_id": released_robot_id,
                    "return_job_id": return_job_id,
                    "promoted": [self._dispatch_result(item) for item in promoted],
                    "pms_report": pms_report,
                }
            event.succeed(before=before, after=after, result=result)
            return result
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, (OperationsError, ValueError, KeyError)):
                raise OperationsError(str(exc)) from exc
            raise

    def job_detail(self, job_id: str) -> dict:
        with self.lock:
            try:
                result = self.jobs.explain_decision(job_id)
                result['lift_wait'] = next((item for item in self.state.lift_wait_projection()
                    if item['job_id'] == job_id), None)
                result['recovery'] = self.recovery.for_job(job_id)
                return result
            except ValueError as exc:
                raise OperationsError(str(exc)) from exc

    def cancel_job(self, job_id: str, *, reason: str = 'cancelled by staff', requested_by: str = 'staff') -> dict:
        event = self.audit_log.start(action='cancel_job', target_type='job', target_id=job_id,
            arguments={'reason': reason, 'requested_by': requested_by})
        try:
            result = self.recovery.request(job_id, reason, requested_by)
            if self.pms_poller and self.state.jobs[job_id].pms_request_id:
                self._report_pms_job(job_id)
            event.succeed(before=None, after=result, result=result)
            return {'action': 'cancelled', **result,
                'state_changes': [{'type': 'job_cancelled', 'job_id': job_id, 'reason': reason}]}
        except Exception as exc:
            event.fail(str(exc))
            raise OperationsError(str(exc)) from exc

    def set_robot_state(self, robot_id: str, state_name: str, reason: str = "") -> dict:
        state_name = state_name.strip().lower()
        event = self.audit_log.start(
            action="set_robot_state",
            target_type="robot",
            target_id=robot_id,
            arguments={"state": state_name, "reason": reason.strip()},
        )
        before = None
        try:
            if state_name not in {"available", "busy", "low_battery", "stuck", "offline"}:
                raise OperationsError(f"unsupported robot state {state_name!r}")
            if state_name in _FAULT_TO_DOMAIN and not reason.strip():
                raise OperationsError("a reason is required for robot faults")
            with self.lock:
                self._require_robot(robot_id)
                before = self._robot_record(robot_id)
                domain_robot = self.state.robots[robot_id]
                if state_name == "available":
                    simulator = self.robot_service.get(robot_id)
                    if (domain_robot.current_job_id or simulator.current_job_id
                            or simulator.inside_lift or simulator.crossing_uncertain
                            or getattr(simulator, 'occupied_lift_id', None)
                            or (isinstance(simulator, DeliveryRobotSimulator)
                                and (simulator._target_waypoint is not None or simulator._move_remaining_s > 0
                                     or simulator._pending_map_level is not None
                                     or simulator._relocalize_remaining_s > 0))
                            or robot_id in self.state.execution_claims
                            or robot_id in self.state.command_permits
                            or any(w.robot_id == robot_id and w.thread and w.thread.is_alive()
                                   for w in self._workflows.values())
                            or any(r.robot_id == robot_id for r in self.state.active_lift_reservations())
                            or any(w.robot_id == robot_id and w.status == 'waiting' and self.state._valid_lift_wait(w)
                                   for w in self.state.lift_wait_requests.values())
                            or any(r.robot_id == robot_id and r.phase != 'completed'
                                   for r in self.state.cancellation_recoveries.values())
                            or any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE
                                   and h.status.value != 'resolved' for h in self.state.handoffs.values())):
                        raise OperationsError("robot has active work or recovery; use physical recovery controls")

                results: list[DispatchResult] = []
                if state_name in _FAULT_TO_DOMAIN:
                    self._cancel_robot_workflow(robot_id, reason.strip())
                    pending_recovery = next((r for r in self.state.cancellation_recoveries.values()
                        if r.robot_id == robot_id and r.phase != 'completed'), None)
                    if pending_recovery:
                        self.robot_service.fault_robot(robot_id, state_name, reason.strip())
                        domain_robot.state = _FAULT_TO_DOMAIN[state_name]
                        self.recovery._manual(pending_recovery, reason.strip())
                    else:
                        results = self.dispatch.handle_robot_failure(
                            robot_id,
                            reason.strip(),
                            failure_state=_FAULT_TO_DOMAIN[state_name],
                        )
                    self._sync_robot_from_simulator(robot_id)
                else:
                    self.robot_service.fault_robot(robot_id, state_name, reason.strip())
                    self._sync_robot_from_simulator(robot_id)
                    self._reconcile_delivery_charging(robot_id)
                    if state_name == "low_battery":
                        domain_robot.battery_pct = self.robot_service.get(robot_id).robot_status().battery_pct
                    if state_name == "available":
                        results = self.dispatch.promote_queued_jobs()

                self.state.assert_valid()
                after = self._robot_record(robot_id)
                result = {
                    "action": "robot_state_changed",
                    "robot": after,
                    "dispatch_results": [self._dispatch_result(item) for item in results],
                    "pms_report": self._report_pms_job(domain_robot.current_job_id) if domain_robot.current_job_id else None,
                }
            event.succeed(before=before, after=after, result=result)
            return result
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, OperationsError):
                raise
            if isinstance(exc, (KeyError, ValueError)):
                raise OperationsError(str(exc)) from exc
            raise

    def force_current_job_fail(self, robot_id: str, reason: str, *, expected_job_id=None, expected_generation=None) -> dict:
        event = self.audit_log.start(
            action="force_current_job_fail",
            target_type="robot",
            target_id=robot_id,
            arguments={"reason": reason.strip()},
        )
        before = None
        try:
            if not reason.strip():
                raise OperationsError("a failure reason is required")
            with self.lock:
                self._require_robot(robot_id)
                if expected_job_id is not None or expected_generation is not None:
                    self.state.require_assignment(robot_id, expected_job_id, expected_generation)
                before = self._robot_record(robot_id)
                job_id = self.state.robots[robot_id].current_job_id
                if not job_id:
                    raise OperationsError(f"robot {robot_id} has no current job")
                pending_recovery = next((r for r in self.state.cancellation_recoveries.values()
                    if r.robot_id == robot_id and r.phase != 'completed'), None)
                if pending_recovery:
                    self.robot_service.force_current_job_fail(robot_id, reason.strip())
                    self.state.robots[robot_id].state = RobotState.STUCK
                    self.recovery._manual(pending_recovery, reason.strip())
                    results = []
                else:
                    results = self.dispatch.handle_robot_failure(
                        robot_id,
                        reason.strip(),
                        failure_state=RobotState.STUCK,
                    )
                self._cancel_robot_workflow(robot_id, reason.strip())
                self._sync_robot_from_simulator(robot_id)
                self.state.assert_valid()
                after = self._robot_record(robot_id)
                result = {
                    "action": "current_job_failed",
                    "job_id": job_id,
                    "robot": after,
                    "dispatch_results": [self._dispatch_result(item) for item in results],
                    "pms_report": self._report_pms_job(job_id),
                }
            event.succeed(before=before, after=after, result=result)
            return result
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, OperationsError):
                raise
            if isinstance(exc, (KeyError, ValueError)):
                raise OperationsError(str(exc)) from exc
            raise

    def take_lift_out_of_service(self, lift_id: str, seconds: float) -> dict:
        if not math.isfinite(seconds) or seconds <= 0 or seconds > 86400:
            raise OperationsError("seconds must be greater than 0 and no more than 86400")
        client = self._require_lift(lift_id)
        event = self.audit_log.start(
            action="lift_out_of_service",
            target_type="lift",
            target_id=lift_id,
            arguments={"seconds": seconds},
        )
        before = self._safe_lift_record(lift_id, client, [])
        try:
            result = client.take_out_of_service(seconds)
            after = self._wait_lift_fault(lift_id, client, expected=True)
            if not after["reachable"] or "out_of_service" not in after["status_flags"]:
                raise OperationsError("lift did not confirm out-of-service state")
            if self.lift_orchestrator and hasattr(self.lift_orchestrator, 'routing'):
                self.lift_orchestrator.routing.report_fault(lift_id, 'out of service')
            payload = {"action": "lift_out_of_service", "lift": after, "controller_result": result}
            event.succeed(before=before, after=after, result=payload)
            return payload
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, OperationsError):
                raise
            raise OperationsError(str(exc)) from exc

    def restore_lift(self, lift_id: str) -> dict:
        client = self._require_lift(lift_id)
        event = self.audit_log.start(
            action="restore_lift",
            target_type="lift",
            target_id=lift_id,
        )
        before = self._safe_lift_record(lift_id, client, [])
        try:
            result = client.restore()
            after = self._wait_lift_fault(lift_id, client, expected=False)
            if not after["reachable"] or "out_of_service" in after["status_flags"]:
                raise OperationsError("lift did not confirm restored state")
            if self.lift_orchestrator and hasattr(self.lift_orchestrator, 'routing'):
                self.lift_orchestrator.routing.clear_hold(lift_id)
            payload = {"action": "lift_restored", "lift": after, "controller_result": result}
            event.succeed(before=before, after=after, result=payload)
            return payload
        except Exception as exc:
            event.fail(str(exc), before=before)
            if isinstance(exc, OperationsError):
                raise
            raise OperationsError(str(exc)) from exc

    def _wait_lift_fault(self, lift_id: str, client: LiftClient, *, expected: bool) -> dict:
        deadline = time.monotonic() + 1.5
        while True:
            observed = self._safe_lift_record(lift_id, client, [])
            if observed['reachable'] and ('out_of_service' in observed['status_flags']) == expected:
                return observed
            if time.monotonic() >= deadline:
                return observed
            time.sleep(.05)

    def advance_time(self, seconds: float) -> dict:
        with self._advance_lock:
            if self.time_mode != "simulation":
                raise OperationsError("Switch to simulation time before manually advancing the operational clock")
            return self._advance_time(seconds)

    def _advance_time(self, seconds: float) -> dict:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0 or seconds > 3600:
            raise OperationsError("seconds must be greater than 0 and no more than 3600")
        event = self.audit_log.start(
            action="advance_simulated_time",
            target_type="simulation",
            target_id="robot_fleet",
            arguments={"seconds": seconds},
        )
        try:
            with self.lock:
                store = getattr(self.state, 'store', None)
                if store and (store.failed or store.closed):
                    raise OperationsError('storage unavailable; simulation and dispatch stopped')
                before = {"simulated_time_s": self.simulated_time_s, "robots": self.robot_service.status_all()}
                for job in self.state.jobs.values():
                    if job.state == JobState.AT_DOOR:
                        self._at_door_since_s.setdefault(job.id, self.simulated_time_s)
                charge_us = int(math.floor(seconds * 1_000_000 + .5))
                for robot_id in self.robot_service.robots:
                    self._advance_delivery_charging(robot_id, charge_us)
                self._tick_idle_robots(seconds)
                self.simulated_time_s += seconds
                self.pms_time_s += seconds
                for robot_id in self.robot_service.robots:
                    self._sync_robot_from_simulator(robot_id)

            # Partner I/O and lift workflows must never hold the aggregate
            # lock. Dashboard reads and fault controls remain responsive while
            # a controller is travelling or the PMS is unavailable.
            pms_report = self._advance_and_poll_pms()
            with self.lock:
                promoted = self.dispatch.promote_queued_jobs()
                timeout_results = self._process_at_door_timeouts()
                self.state.assert_valid()
            workflow_results = self._start_assigned_workflows()
            with self.lock:
                after = {"simulated_time_s": self.simulated_time_s, "robots": self.robot_service.status_all()}
                result = {
                    "action": "time_advanced",
                    "seconds": seconds,
                    "simulated_time_s": self.simulated_time_s,
                    "pms": pms_report,
                    "queue_promotions": [self._dispatch_result(item) for item in promoted],
                    "workflows": workflow_results,
                    "timeouts": timeout_results,
                }
            event.succeed(before=before, after=after, result=result)
            return result
        except Exception as exc:
            event.fail(str(exc))
            if isinstance(exc, (OperationsError, ValueError)):
                raise OperationsError(str(exc)) from exc
            raise

    def _advance_and_poll_pms(self) -> Optional[dict]:
        if self.pms_poller is None:
            return None
        clock_minutes = int(self.pms_time_s // 60)
        from app.pms.errors import PmsError
        try:
            self.pms_poller.client.set_clock(clock_minutes)
        except PmsError as exc:
            self.last_pms_report = {'clock_minutes': clock_minutes, 'errors': [str(exc)], 'processed': 0, 'duplicates': 0}
            return self.last_pms_report
        report = self.pms_poller.poll_until_caught_up()
        payload = {
            "clock_minutes": clock_minutes,
            "fetched": report.fetched,
            "processed": report.processed,
            "duplicates": report.duplicates,
            "statuses_posted": report.statuses_posted,
            "pending_statuses": report.pending_statuses,
            "errors": list(report.errors),
            "cursor": report.cursor_after,
        }
        self.last_pms_report = payload
        return payload

    def _start_assigned_workflows(self) -> list[dict]:
        if self._closed.is_set():
            return []
        with self.lock:
            assigned = [
                (job.id, job.assigned_robot_id)
                for job in self.state.jobs.values()
                if job.state == JobState.ASSIGNED and job.assigned_robot_id
            ]
        started = []
        with self._workflow_lock:
            for job_id, robot_id in assigned:
                if self.state.jobs[job_id].state != JobState.ASSIGNED or self.state.robots[robot_id].current_job_id != job_id:
                    continue
                if self.state.jobs[job_id].type == JobType.CANCELLATION_RECOVERY:
                    recovery = self.state.cancellation_recoveries.get(self.state.jobs[job_id].cancellation_recovery_id)
                    if not recovery or recovery.phase != 'returning':
                        continue
                existing = self._workflows.get(job_id)
                if existing and existing.status in {"active", "completed", "cancelled", "failed"}:
                    continue
                record = WorkflowRecord(job_id=job_id, robot_id=robot_id,
                    assignment_generation=self.state.robots[robot_id].assignment_generation,
                    recovery_id=self.state.jobs[job_id].cancellation_recovery_id)
                thread = threading.Thread(
                    target=self._run_job_workflow,
                    args=(record,),
                    name=f"workflow-{job_id}",
                    daemon=True,
                )
                record.thread = thread
                self._workflows[job_id] = record
                thread.start()
                if record.recovery_id and self.state.jobs[job_id].type == JobType.CANCELLATION_RECOVERY:
                    threading.Thread(target=self._await_recovery_worker,
                        args=(record,), name=f'recovery-supervisor-{record.recovery_id}',
                        daemon=True).start()
                started.append(record.to_dict())
        return started

    def _await_recovery_worker(self, record: WorkflowRecord) -> None:
        if record.thread:
            record.thread.join()
        if not self._closed.is_set():
            self.recovery.supervise(record.recovery_id)

    def _run_job_workflow(self, record: WorkflowRecord) -> None:
        audit = self.audit_log.start(action='job_workflow', target_type='job', target_id=record.job_id, arguments={'robot_id': record.robot_id})
        result = {"success": False, "job_id": record.job_id, "robot_id": record.robot_id}
        try:
            with self.lock:
                self.state.claim_execution(record.robot_id, record.job_id,
                    record.assignment_generation, record.run_id)
            with self.lock:
                job = self.state.jobs.get(record.job_id)
                if job is None or job.state != JobState.ASSIGNED:
                    record.cancel("job is no longer assigned")
                    return
                job_type = job.type
                room = job.room
                origin_point = job.origin_point
                origin_level = job.origin_level or 1
                destination_point = job.destination_point
                destination_level = job.destination_level or job.target_level

            if job_type == JobType.CANCELLATION_RECOVERY:
                recovery = self.state.cancellation_recoveries[record.recovery_id]
                record.set_phase('returning')
                result = self._move_job(job.id, record.robot_id,
                    recovery.target_level, recovery.target_point)
                if not result['success']:
                    raise OperationsError(result.get('failure_reason') or 'recovery travel failed')
                with self.lock:
                    self.state.require_execution(record.robot_id, record.job_id,
                        record.assignment_generation, record.run_id)
                    status = self.robot_service.get(record.robot_id).robot_status()
                    if (status.level != recovery.target_level or
                        (status.point != recovery.target_point and status.nearest_waypoint != recovery.target_point) or
                        status.inside_lift or status.busy):
                        raise OperationsError('recovery target arrival was not verified')
                    recovery.transition('awaiting_cargo' if recovery.cargo_confirmation_required else 'ready_to_release')
                    self.state.recovery_event(recovery, 'recovery_arrived')
                    record.set_phase(recovery.phase)
            elif job_type == JobType.RETURN_TO_DOCK:
                self._set_workflow_phase(job.id, "returning_to_dock")
                result = self._move_job(job.id, record.robot_id, 1, "DOCK")
                if not result["success"]:
                    raise OperationsError(result.get("failure_reason") or "could not reach dock")
                with self.lock:
                    self._check_job_running(job.id)
                    job.transition_to(JobState.AT_DOOR, message="robot reached dock")
                    job.transition_to(JobState.DONE, message="empty robot docked")
                    self.dispatch.release_robot(job.id, unloaded=True)
                    record.set_phase("docked")
                    self.dispatch.promote_queued_jobs()
            elif job_type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY):
                record.set_phase("travelling_to_guest")
                result = self._move_job(
                    record.job_id,
                    record.robot_id,
                    parse_room(room or "").robot_level,
                    room or "",
                )
                if result["success"] and not record.cancel_event.is_set():
                    with self.lock:
                        job = self.state.jobs[record.job_id]
                        if job.state == JobState.ASSIGNED:
                            job.transition_to(JobState.AT_DOOR, message="robot reached guest door")
                        self._at_door_since_s[job.id] = self.simulated_time_s
                    record.set_phase("awaiting_guest")
                self._report_pms_job(record.job_id)
            else:
                record.set_phase("travelling_to_load")
                result = self._move_job(
                    record.job_id,
                    record.robot_id,
                    origin_level,
                    origin_point or "",
                )
                if not result["success"]:
                    raise OperationsError(result.get("failure_reason") or "could not reach loading point")
                record.set_phase("awaiting_load")
                with self.lock:
                    self.state.jobs[record.job_id].add_event(
                        "system",
                        "logistics cart awaiting staff load",
                        {"origin_point": origin_point, "origin_level": origin_level},
                    )
                while not record.loaded_event.wait(0.1):
                    if record.cancel_event.is_set():
                        raise OperationsError(record.failure_reason or "workflow interrupted")
                if record.cancel_event.is_set():
                    raise OperationsError(record.failure_reason or "workflow interrupted")
                record.set_phase("travelling_to_destination")
                result = self._move_job(
                    record.job_id,
                    record.robot_id,
                    destination_level or origin_level,
                    destination_point or "",
                )
                if result["success"] and not record.cancel_event.is_set():
                    with self.lock:
                        job = self.state.jobs[record.job_id]
                        if job.state == JobState.ASSIGNED:
                            job.transition_to(JobState.AT_DOOR, message="logistics cart awaiting unload")
                        self._at_door_since_s[job.id] = self.simulated_time_s
                    record.set_phase("awaiting_unload")

            if not result.get("success"):
                raise OperationsError(result.get("failure_reason") or "robot movement failed")
            if record.cancel_event.is_set() and result.get("success"):
                result = {**result, "success": False, "failure_reason": record.failure_reason or "workflow interrupted"}
        except GracefulCancellation as exc:
            result = {'success': False, 'job_id': record.job_id, 'robot_id': record.robot_id,
                'failure_reason': str(exc), 'outcome': 'cancelled_stable'}
        except Exception as exc:
            with self.lock:
                job = self.state.jobs.get(record.job_id)
                already_handled = bool(job and job.state in {JobState.WITH_HUMAN, JobState.FAILED})
                if job and job.type == JobType.CANCELLATION_RECOVERY:
                    recovery = self.state.cancellation_recoveries.get(record.recovery_id)
                    if recovery:
                        self.recovery._manual(recovery, f'automatic recovery stopped: {exc}')
                    fault_results = []
                elif not already_handled:
                    fault_results = self.dispatch.handle_robot_failure(
                        record.robot_id,
                        f"job workflow failed: {exc}",
                        failure_state=RobotState.STUCK,
                    )
                else:
                    fault_results = []
                self._report_pms_job(record.job_id)
            result = {
                "success": False,
                "job_id": record.job_id,
                "robot_id": record.robot_id,
                "failure_reason": str(exc),
                "handoffs": [self._dispatch_result(item) for item in fault_results],
            }
        finally:
            with self.lock:
                if self.state.robots[record.robot_id].current_job_id == record.job_id:
                    self._sync_robot_from_simulator(record.robot_id)
                self.state.finish_execution(record.robot_id, record.job_id,
                    record.assignment_generation, record.run_id)
            if record.status != "cancelled":
                record.finish(result)
            if result.get('success') and not record.cancel_event.is_set():
                audit.succeed(before=None, after=self.jobs.summarize_job(record.job_id), result=result)
            else:
                audit.fail(record.failure_reason or result.get('failure_reason') or 'workflow interrupted')
            self.recovery.supervise()

    def _cancel_robot_workflow(self, robot_id: str, reason: str) -> None:
        with self._workflow_lock:
            for record in self._workflows.values():
                if record.robot_id == robot_id and record.status == "active":
                    record.cancel(reason or "workflow interrupted")
                    self.state.cancel_lift_waits_for_job(record.job_id, 'workflow_cancelled', reason or 'workflow interrupted')

    def _check_job_running(self, job_id: str) -> None:
        with self.lock:
            job = self.state.jobs[job_id]
            record = self._workflows.get(job_id)
            if self._closed.is_set() or (record and record.cancel_event.is_set()) or job.state not in {JobState.ASSIGNED, JobState.AT_DOOR}:
                raise OperationsError('job interrupted; cargo remains with robot pending recovery')
            if not job.assigned_robot_id or self.state.robots[job.assigned_robot_id].current_job_id != job_id:
                raise OperationsError('robot assignment changed; movement stopped')

    def _move_job(self, job_id: str, robot_id: str, destination_level: int, final_destination: str) -> dict:
        self._check_job_running(job_id)
        adapter = self.robot_service.adapter_for(robot_id)
        if adapter.status().level == destination_level:
            with self.lock:
                self._check_job_running(job_id)
                record = self._workflows.get(job_id)
                if not record or record.thread is not threading.current_thread():
                    raise OperationsError('movement requires the current execution owner')
                command_id = self.state.issue_command(robot_id, job_id,
                    record.assignment_generation, record.run_id,
                    'move_to_destination', final_destination)
                record.committed_command_id = command_id
                record.committed_command_kind = 'move_to_destination'
            try:
                adapter.go_to_destination(final_destination)
                self._wait_simulated_robot(adapter)
            finally:
                with self.lock:
                    self.state.finish_command(robot_id, command_id)
                    record.committed_command_id = None
                    record.committed_command_kind = None
            return {'success': True, 'job_id': job_id, 'robot_id': robot_id, 'lift_id': None}
        record = self._workflows.get(job_id)
        if record:
            record.set_phase('waiting_for_lift')
        self._check_job_running(job_id)
        return self._move_job_in_car(job_id, robot_id, destination_level, final_destination)

    def _move_job_in_car(self, job_id: str, robot_id: str, destination_level: int, final_destination: str) -> dict:
        adapter = self.robot_service.adapter_for(robot_id)
        pickup_level = adapter.status().level
        if pickup_level == destination_level:
            return self._move_job(job_id, robot_id, destination_level, final_destination)
        if self.lift_orchestrator is None or not self.lift_orchestrator.lift_clients:
            return {
                "success": False,
                "job_id": job_id,
                "robot_id": robot_id,
                "lift_id": "1",
                "failure_reason": "Elevator orchestration is unavailable",
            }
        ride = self.lift_orchestrator.run_ride(
            LiftRideRequest(
                job_id=job_id,
                robot_id=robot_id,
                lift_id="1",
                pickup_floor=lift_floor_from_level(pickup_level),
                destination_floor=lift_floor_from_level(destination_level),
                destination_level=destination_level,
                final_destination=final_destination,
                workflow_run_id=self._workflows[job_id].run_id,
                assignment_generation=self._workflows[job_id].assignment_generation,
            ),
            check_running=lambda: self._check_job_running(job_id),
        )
        return {
            "success": ride.success,
            "job_id": job_id,
            "robot_id": robot_id,
            "lift_id": ride.lift_id,
            "reservation_id": ride.reservation_id,
            "failure_reason": ride.failure_reason,
            "outcome": ride.outcome,
            "events": [
                {
                    "name": event.name,
                    "message": event.message,
                    "timestamp": event.timestamp.isoformat(),
                    "metadata": dict(event.metadata),
                }
                for event in ride.events
            ],
        }

    def _wait_simulated_robot(self, adapter, timeout_s: float = 30.0) -> None:
        elapsed = 0.0
        while adapter.status().busy:
            if elapsed >= timeout_s:
                raise OperationsError(f"robot {adapter.robot_id} did not complete movement")
            self._tick_workflow_robot(adapter.robot_id, 1)
            elapsed += 1
        if adapter.status().state in {RobotRuntimeState.STUCK, RobotRuntimeState.OFFLINE, RobotRuntimeState.BLOCKED, RobotRuntimeState.LOST}:
            raise OperationsError("robot cannot continue movement")
        record = next((w for w in self._workflows.values()
            if w.robot_id == adapter.robot_id and w.thread is threading.current_thread()), None)
        if record and record.graceful_cancel_event.is_set():
            raise GracefulCancellation('cancelled after accepted movement reached a known point')

    def _process_at_door_timeouts(self) -> list[dict]:
        results = []
        for job in list(self.state.jobs.values()):
            if job.state != JobState.AT_DOOR or job.type == JobType.LOGISTICS_RUN:
                continue
            since = self._at_door_since_s.setdefault(job.id, self.simulated_time_s)
            if self.simulated_time_s - since < 180:
                continue
            previous = self._workflows.get(job.id)
            if previous and previous.thread and previous.thread.is_alive():
                continue
            record = WorkflowRecord(job_id=job.id, robot_id=job.assigned_robot_id,
                assignment_generation=self.state.robots[job.assigned_robot_id].assignment_generation,
                phase='returning_to_dock')
            thread = threading.Thread(target=self._return_timed_out_job, args=(record,), daemon=True)
            record.thread = thread
            self._workflows[job.id] = record
            thread.start()
            results.append({'job_id': job.id, 'action': 'return_started'})
        return results

    def _return_timed_out_job(self, record: WorkflowRecord) -> None:
        try:
            self.state.claim_execution(record.robot_id, record.job_id,
                record.assignment_generation, record.run_id)
            result = self._move_job(record.job_id, record.robot_id, 1, 'DOCK')
            with self.lock:
                job = self.state.jobs[record.job_id]
                reason = 'guest did not collect within 3 minutes; ' + ('robot at dock awaiting staff unload' if result['success'] else 'robot could not return; maintenance recovery required')
                if job.state == JobState.AT_DOOR:
                    self.state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason=reason, related_robot_id=record.robot_id)
                self._at_door_since_s.pop(job.id, None)
                self._sync_robot_from_simulator(record.robot_id)
            self._report_pms_job(record.job_id)
            record.finish(result)
        except Exception as exc:
            with self.lock:
                job = self.state.jobs[record.job_id]
                if job.state == JobState.AT_DOOR:
                    self.dispatch.handle_robot_failure(record.robot_id, str(exc))
            self._report_pms_job(record.job_id)
            record.finish({'success': False, 'failure_reason': str(exc)})
        finally:
            self.state.finish_execution(record.robot_id, record.job_id,
                record.assignment_generation, record.run_id)
            self.recovery.supervise()

    def recover_lift_robot(self, robot_id: str, *, reservation_id: str, expected_job_id: str,
                           expected_generation: int, level: int, confirmed: bool,
                           car_clear: bool, cargo_removed: bool, recovered_by: str, note: str) -> dict:
        """Staff-mediated extraction for the local robot simulator.

        Confirmation records a completed physical inspection; it does not command
        a robot through a faulted threshold. A hardware adapter must supply actual
        occupancy evidence before exposing this operation in a deployment.
        """
        event = self.audit_log.start(action='recover_lift_robot', target_type='robot', target_id=robot_id,
            arguments={'reservation_id': reservation_id, 'expected_job_id': expected_job_id,
                       'expected_generation': expected_generation, 'level': level,
                       'recovered_by': recovered_by, 'note': note})
        try:
            if confirmed is not True or car_clear is not True or cargo_removed is not True or not recovered_by.strip() or not note.strip():
                raise OperationsError('confirm robot extracted, car and threshold clear, and cargo removed; name the staff member and record a note')
            if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 7:
                raise OperationsError('recovery level must be an integer from 1 to 7')
            with self.lock:
                self.state.require_assignment(robot_id, expected_job_id, expected_generation)
                reservation = self.state.lift_reservations.get(reservation_id)
                if not reservation or not reservation.active or reservation.robot_id != robot_id or reservation.job_id != expected_job_id:
                    raise OperationsError('stale or mismatched lift reservation')
                if any(w.robot_id == robot_id and w.thread and w.thread.is_alive() for w in self._workflows.values()):
                    raise OperationsError('wait for the interrupted workflow to stop before extraction confirmation')
                if self.state.jobs[expected_job_id].state not in {JobState.FAILED, JobState.WITH_HUMAN, JobState.DONE}:
                    raise OperationsError('hand off or cancel the active job first')
                if not any(h.team == Team.MAINTENANCE and h.related_robot_id == robot_id and h.job_id == expected_job_id and h.status.value != 'resolved' for h in self.state.handoffs.values()):
                    raise OperationsError('an open maintenance handoff is required')
                recovery = next((r for r in self.state.cancellation_recoveries.values()
                    if r.robot_id == robot_id and r.phase != 'completed'), None)
                if recovery:
                    if (recovery.phase not in {'manual_required', 'restart_quarantined'} or
                        expected_job_id != (recovery.recovery_job_id or recovery.original_job_id)):
                        raise OperationsError('cancellation recovery is not ready for extraction confirmation')
                    if robot_id in self.state.execution_claims or robot_id in self.state.command_permits:
                        raise OperationsError('robot still has an active command owner')
                    if any(w.robot_id == robot_id and w.status == 'waiting'
                           for w in self.state.lift_wait_requests.values()):
                        raise OperationsError('robot still has an active lift wait')
                    linked = set(recovery.maintenance_handoff_ids)
                    if any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE and
                           h.status.value != 'resolved' and h.id not in linked
                           for h in self.state.handoffs.values()):
                        raise OperationsError('unrelated maintenance work remains open for this robot')
                lift_id = reservation.lift_id
            sample = self._require_lift(lift_id).ensure_available()
            if sample.current_floor != level - 1 or sample.motion.name != 'IDLE' or not sample.at_door_zone or sample.door_state.name != 'OPEN':
                raise OperationsError('verify stationary car, open doors and recovery landing before confirming extraction')
            with self.lock:
                self.state.require_assignment(robot_id, expected_job_id, expected_generation)
                if not reservation.active:
                    raise OperationsError('reservation already recovered')
                simulator = self.robot_service.get(robot_id)
                simulator.crossing_guard = None
                simulator.crossing_uncertain = False
                simulator.inside_lift = False
                if hasattr(simulator, 'occupied_lift_id'):
                    simulator.occupied_lift_id = None
                simulator.mark_lift_doors_closed()
                for name in ('_move_remaining_s', '_relocalize_remaining_s', '_hold_remaining_s'):
                    if hasattr(simulator, name): setattr(simulator, name, 0.0)
                for name in ('_target_waypoint', '_pending_map_level', '_target_point'):
                    if hasattr(simulator, name): setattr(simulator, name, None)
                if hasattr(simulator, 'physical_level'):
                    simulator.physical_level = simulator.active_map_level = level
                    simulator.nearest_waypoint = 'ELEV_WAIT'
                else:
                    simulator.level = level
                    simulator.point = 'LIFT'
                self.state.release_lift_reservation(reservation_id)
                if recovery:
                    result = self.recovery.confirm(recovery.id, robot_id, expected_job_id,
                        expected_generation, recovered_by, note)
                else:
                    result = self.recover_robot(robot_id, confirmed=True, note=f'{recovered_by}: {note}')
                self.state.jobs[expected_job_id].add_event('maintenance', 'lift occupancy reconciled after staff extraction',
                    {'reservation_id': reservation_id, 'recovered_by': recovered_by, 'level': level, 'note': note})
                event.succeed(before=None, after=result['robot'], result=result)
            return result
        except Exception as exc:
            event.fail(str(exc))
            raise OperationsError(str(exc)) from exc

    def report_lift_fault(self, lift_id: str, job_id: str, reason: str) -> dict:
        if job_id not in self.state.jobs:
            raise OperationsError(f'unknown job {job_id}')
        if not reason.strip():
            raise OperationsError('lift fault reason is required')
        if not self.lift_orchestrator or not hasattr(self.lift_orchestrator, 'routing'):
            raise OperationsError('lift routing is unavailable')
        incident = self.lift_orchestrator.routing.report_fault(lift_id, reason.strip())
        self.state.jobs[job_id].add_event('operator', f'lift {lift_id} fault reported',
            {'lift_id': lift_id, 'reason': reason.strip()})
        return {'action': 'report_lift_fault', 'incident': incident, 'job_id': job_id,
            'job_state': self.state.jobs[job_id].state.value}

    def recover_robot(self, robot_id: str, *, confirmed: bool, note: str, expected_job_id=None,
                      expected_generation=None, recovery_id=None, confirmed_by=None) -> dict:
        event = self.audit_log.start(action='recover_robot', target_type='robot', target_id=robot_id, arguments={'confirmed': confirmed, 'note': note})
        try:
            with self.lock:
                if confirmed is not True or not note.strip():
                    raise OperationsError('confirm goods removed and robot checked, with a recovery note')
                self._require_robot(robot_id)
                pending_recovery = next((r for r in self.state.cancellation_recoveries.values()
                    if r.robot_id == robot_id and r.phase != 'completed'), None)
                if pending_recovery:
                    if (not recovery_id or recovery_id != pending_recovery.id or
                        expected_job_id is None or expected_generation is None or not confirmed_by):
                        raise OperationsError('current recovery ID, job, generation, and staff name are required')
                    result = self.recovery.confirm(recovery_id, robot_id, expected_job_id,
                        expected_generation, confirmed_by, note)
                    event.succeed(before=None, after=result['robot'], result=result)
                    return result
                if expected_job_id is not None or expected_generation is not None:
                    self.state.require_assignment(robot_id, expected_job_id, expected_generation)
                simulator = self.robot_service.get(robot_id)
                before = self._robot_record(robot_id)
                if simulator.robot_status().inside_lift or simulator.crossing_uncertain or any(r.robot_id == robot_id for r in self.state.active_lift_reservations()):
                    raise OperationsError('car occupancy is not clear; maintenance must recover the robot from the lift first')
                if any(r.robot_id == robot_id and r.thread and r.thread.is_alive() for r in self._workflows.values()):
                    raise OperationsError('wait for the interrupted workflow to stop before physical recovery')
                if robot_id in self.state.execution_claims or robot_id in self.state.command_permits or any(
                    w.robot_id == robot_id and w.status == 'waiting' and self.state._valid_lift_wait(w)
                    for w in self.state.lift_wait_requests.values()):
                    raise OperationsError('robot still has an active command owner or lift wait')
                job_id = simulator.current_job_id
                if job_id and self.state.jobs[job_id].state not in {JobState.FAILED, JobState.WITH_HUMAN, JobState.DONE}:
                    raise OperationsError('cancel or hand off the active job before recovery')
                if isinstance(simulator, DeliveryRobotSimulator):
                    simulator.clear_recovered_motion_intent()
                simulator.clear_job(unloaded=True)
                simulator.set_available()
                for handoff in self.state.handoffs.values():
                    if handoff.related_robot_id == robot_id and handoff.team == Team.MAINTENANCE:
                        handoff.resolve()
                self._sync_robot_from_simulator(robot_id)
                self._reconcile_delivery_charging(robot_id)
                if job_id:
                    self.state.jobs[job_id].add_event('staff', 'robot recovered and goods removed', {'note': note, 'robot_id': robot_id})
                self.dispatch.promote_queued_jobs()
                self.state.assert_valid()
                result = {'action': 'robot_recovered', 'robot': self._robot_record(robot_id)}
            event.succeed(before=before, after=result['robot'], result=result)
            return result
        except Exception as exc:
            event.fail(str(exc))
            raise OperationsError(str(exc)) from exc

    def close(self) -> None:
        self._closed.set()
        store = getattr(self.state, 'store', None)
        if not getattr(store, 'failed', False):
            with self.lock:
                for request in list(self.state.lift_wait_requests.values()):
                    if request.status == 'waiting':
                        self.state.cancel_lift_waits_for_job(request.job_id, 'shutdown', 'operations runtime shutting down')
        for worker in (self._scheduler, self._pms_worker):
            if worker:
                worker.join(timeout=3)
        for record in list(self._workflows.values()):
            if record.thread and record.thread.is_alive():
                record.cancel('operations runtime shutting down')
                record.loaded_event.set()
                record.thread.join(timeout=2)
        if store and not any(r.thread and r.thread.is_alive() for r in self._workflows.values()) and not any(w and w.is_alive() for w in (self._scheduler, self._pms_worker)):
            with self.lock:
                store.close()

    def _report_pms_job(self, job_id: str) -> Optional[dict]:
        if self.pms_poller is None or job_id not in self.state.jobs:
            return None
        report = self.pms_poller.report_job_update(job_id)
        return {"statuses_posted": report.statuses_posted, "pending_statuses": report.pending_statuses, "errors": list(report.errors)}

    def combined_audit(self) -> list[dict]:
        agent_events = []
        for turn in self._agent_turns():
            item = dict(turn)
            item["kind"] = "agent_turn"
            item["status"] = "failed" if any(call.get("error") for call in item.get("tool_calls", [])) else "succeeded"
            agent_events.append(item)
        domain_events = []
        with self.lock:
            for job in self.state.jobs.values():
                for item in job.history:
                    metadata = item.metadata
                    if item.actor not in {'lift_queue', 'cancellation_recovery'} or not metadata.get('event_id'):
                        continue
                    action = (f"lift_{metadata['lift_queue_event']}" if item.actor == 'lift_queue'
                              else metadata['recovery_event'])
                    domain_events.append({
                        'kind': item.actor, 'id': metadata['event_id'],
                        'created_at': item.timestamp.isoformat(), 'completed_at': item.timestamp.isoformat(),
                        'status': 'succeeded', 'action': action,
                        'target_type': 'job', 'target_id': job.id,
                        'arguments': dict(metadata), 'before': None, 'after': None,
                        'result': dict(metadata), 'error': None,
                    })
        events = agent_events + self.audit_log.list_events() + domain_events
        return sorted(events, key=lambda item: item["created_at"], reverse=True)

    def audit_detail(self, event_id: str) -> dict:
        for event in self.combined_audit():
            if event["id"] == event_id:
                return event
        raise OperationsError(f"unknown audit event {event_id}")

    def set_agent_audit_source(self, source) -> None:
        self._agent_audit_source = source

    def _agent_turns(self) -> list[dict]:
        source = getattr(self, "_agent_audit_source", None)
        return source.list_turns() if source is not None else []

    def _robot_record(self, robot_id: str) -> dict:
        simulator = self.robot_service.get(robot_id).robot_status().to_dict()
        domain = self.state.robots[robot_id]
        simulator["dispatch_state"] = domain.state.value
        simulator["dispatch_battery_pct"] = domain.battery_pct
        simulator["dispatch_current_job_id"] = domain.current_job_id
        simulator["assignment_generation"] = domain.assignment_generation
        simulator["crossing_uncertain"] = self.robot_service.get(robot_id).crossing_uncertain
        simulator["selected_lift_id"] = getattr(self.robot_service.get(robot_id), 'selected_lift_id', None)
        simulator["occupied_lift_id"] = getattr(self.robot_service.get(robot_id), 'occupied_lift_id', None)
        simulator["in_sync"] = (
            simulator["current_job_id"] == domain.current_job_id
            and simulator["battery_pct"] == domain.battery_pct
            and (domain.kind != RobotKind.DELIVERY or
                 ((simulator['state'] == 'charging') == (domain.state == RobotState.CHARGING)
                  and (simulator['state'] != 'charging' or not (simulator['current_job_id'] or domain.current_job_id))))
        )
        if domain.kind == RobotKind.DELIVERY:
            simulator['charging'] = self.delivery_charging_projection(robot_id)
        return simulator

    def delivery_charging_projection(self, robot_id: str) -> dict:
        """Read-only, lock-owned charging and delivery readiness facts."""
        domain = self.state.robots[robot_id]
        simulator = self.robot_service.get(robot_id)
        if domain.kind != RobotKind.DELIVERY or not isinstance(simulator, DeliveryRobotSimulator):
            return {}
        active = (simulator.state == RobotRuntimeState.CHARGING
                  and domain.state == RobotState.CHARGING
                  and self._delivery_charging_allowed(robot_id))
        unheld = (not self._closed.is_set()
                  and not any(w.robot_id == robot_id and w.thread and w.thread.is_alive()
                              for w in self._workflows.values())
                  and robot_id not in self.state.execution_claims
                  and robot_id not in self.state.command_permits
                  and not any(r.robot_id == robot_id for r in self.state.active_lift_reservations())
                  and not any(w.robot_id == robot_id and w.status == 'waiting' and self.state._valid_lift_wait(w)
                              for w in self.state.lift_wait_requests.values())
                  and not any(r.robot_id == robot_id and r.phase != 'completed'
                              for r in self.state.cancellation_recoveries.values())
                  and not any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE
                              and h.status.value != 'resolved' for h in self.state.handoffs.values())
                  and not getattr(getattr(self.state, 'store', None), 'failed', False))
        can_start, _ = domain.can_start(JobType.CHAT_DELIVERY)
        ready = (can_start and unheld and simulator.state in {RobotRuntimeState.IDLE, RobotRuntimeState.CHARGING}
                 and not simulator.fault_reason and not simulator.inside_lift and not simulator.crossing_uncertain
                 and simulator.current_job_id is None and not simulator.laden
                 and simulator.battery_pct == domain.battery_pct
                 and simulator.physical_level == domain.current_level
                 and simulator.active_map_level == domain.active_map_level
                 and simulator.nearest_waypoint == domain.nearest_waypoint
                 and (domain.state != RobotState.CHARGING or active))
        return {'active': active, 'rate_pct_per_minute': 1, 'clock_mode': self.time_mode,
                'start_threshold_pct': 20, 'ready_for_delivery': ready}

    def _sync_robot_from_simulator(self, robot_id: str) -> None:
        status = self.robot_service.get(robot_id).robot_status()
        domain = self.state.robots[robot_id]
        domain.battery_pct = status.battery_pct
        domain.current_level = status.level
        domain.active_map_level = status.active_map_level
        domain.nearest_waypoint = status.nearest_waypoint
        domain.current_point = status.point
        domain.current_job_id = status.current_job_id
        domain.laden = status.laden
        domain.selected_lift_id = getattr(self.robot_service.get(robot_id), 'selected_lift_id', None)
        domain.occupied_lift_id = getattr(self.robot_service.get(robot_id), 'occupied_lift_id', None)
        mapped_state = _RUNTIME_TO_DOMAIN[status.state]
        if mapped_state == RobotState.AVAILABLE and status.current_job_id:
            mapped_state = RobotState.BUSY
        if (mapped_state == RobotState.AVAILABLE and domain.kind == RobotKind.DELIVERY
                and self.state.delivery_charging_hold(robot_id)):
            mapped_state = RobotState.BUSY
        domain.state = mapped_state

    def _lift_records(self, reservations: list[dict]) -> list[dict]:
        with ThreadPoolExecutor(max_workers=max(1, len(self.lift_clients))) as executor:
            futures = {
                lift_id: executor.submit(self._safe_lift_record, lift_id, client, reservations)
                for lift_id, client in self.lift_clients.items()
            }
            return [futures[lift_id].result() for lift_id in sorted(futures)]

    def _safe_lift_record(self, lift_id: str, client: LiftClient, reservations: list[dict]) -> dict:
        observed_at = utc_now().isoformat()
        active = next(
            (item for item in reservations if item["lift_id"] == lift_id and item["active"]),
            None,
        )
        try:
            snapshot = client.snapshot()
            record = self._lift_snapshot_to_dict(snapshot, active)
            record.update(observation_started_at=observed_at, observation_completed_at=utc_now().isoformat())
            return record
        except Exception as exc:
            return {
                "lift_id": lift_id,
                "reachable": False,
                "status": "unreachable",
                "error": str(exc),
                "current_floor": None,
                "motion": "unknown",
                "door_state": "unknown",
                "mode": "unknown",
                "status_flags": [],
                "status_flags_value": None,
                "car_position_cm": None,
                "at_door_zone": False,
                "control_enabled": False,
                "active_reservation": active,
            }

    @staticmethod
    def _lift_snapshot_to_dict(snapshot: LiftSnapshot, active_reservation: Optional[dict]) -> dict:
        flags = []
        for bit, name in (
            (FLAG_DOOR_OBSTRUCTED, "door_obstructed"),
            (FLAG_OVERLOAD, "overload"),
            (FLAG_INSPECTION, "inspection"),
            (FLAG_OUT_OF_SERVICE, "out_of_service"),
        ):
            if snapshot.status_flags & bit:
                flags.append(name)
        if "out_of_service" in flags:
            status = "out_of_service"
        elif "inspection" in flags:
            status = "inspection"
        elif flags:
            status = "fault"
        elif snapshot.motion.name.lower() != "idle":
            status = "moving"
        else:
            status = "available"
        return {
            "lift_id": snapshot.lift_id,
            "reachable": True,
            "status": status,
            "error": None,
            "current_floor": snapshot.current_floor,
            "motion": snapshot.motion.name.lower(),
            "door_state": snapshot.door_state.name.lower(),
            "mode": snapshot.mode_state.name.lower(),
            "status_flags": flags,
            "status_flags_value": snapshot.status_flags,
            "car_position_cm": snapshot.car_position_cm,
            "at_door_zone": snapshot.at_door_zone,
            "control_enabled": snapshot.control_enabled,
            "active_reservation": active_reservation,
        }

    @staticmethod
    def _reservation_to_dict(reservation) -> dict:
        return {
            "reservation_id": reservation.id,
            "lift_id": reservation.lift_id,
            "robot_id": reservation.robot_id,
            "job_id": reservation.job_id,
            "pickup_floor": reservation.pickup_floor,
            "destination_floor": reservation.destination_floor,
            "state": reservation.state.value,
            "active": reservation.active,
            "created_at": reservation.created_at.isoformat(),
            "updated_at": reservation.updated_at.isoformat(),
        }

    @staticmethod
    def _dispatch_result(result: DispatchResult) -> dict:
        return {
            "action": result.action.value,
            "reason": result.reason,
            "job_id": result.job_id,
            "robot_id": result.robot_id,
            "handoff_id": result.handoff_id,
            "team": result.team.value if result.team else None,
        }

    @staticmethod
    def _failure_records(robots: list[dict], lifts: list[dict], jobs: list[dict]) -> list[dict]:
        failures = []
        for robot in robots:
            if robot["state"] in {"blocked", "stuck", "offline", "lost"} or robot.get("fault_reason"):
                failures.append(
                    {
                        "id": f"robot:{robot['robot_id']}",
                        "source": "robot",
                        "severity": "critical" if robot["state"] in {"offline", "lost", "stuck"} else "warning",
                        "reason": robot.get("fault_reason") or robot["state"].replace("_", " "),
                        "robot_id": robot["robot_id"],
                        "job_id": robot.get("current_job_id"),
                        "lift_id": None,
                        "timestamp": None,
                    }
                )
        for lift in lifts:
            if lift.get('routing_hold') or not lift["reachable"] or lift["status"] in {"out_of_service", "inspection", "fault"}:
                failures.append(
                    {
                        "id": f"lift:{lift['lift_id']}",
                        "source": "lift",
                        "severity": "critical",
                        "reason": lift.get('routing_hold') or lift.get("error") or lift["status"].replace("_", " "),
                        "robot_id": None,
                        "job_id": (lift.get("active_reservation") or {}).get("job_id"),
                        "lift_id": lift["lift_id"],
                        "timestamp": None,
                    }
                )
        for job in jobs:
            if job["state"] == JobState.FAILED.value or (job.get("workflow") or {}).get("status") == "failed":
                failures.append(
                    {
                        "id": f"job:{job['job_id']}",
                        "source": "job",
                        "severity": "critical",
                        "reason": job.get("failure_reason") or "job failed",
                        "robot_id": job.get("assigned_robot_id"),
                        "job_id": job["job_id"],
                        "lift_id": None,
                        "timestamp": job.get("updated_at"),
                    }
                )
        return failures

    def _require_robot(self, robot_id: str) -> None:
        if robot_id not in self.robot_service.robots or robot_id not in self.state.robots:
            raise OperationsError(f"unknown robot {robot_id}")

    def _require_lift(self, lift_id: str) -> LiftClient:
        try:
            return self.lift_clients[lift_id]
        except KeyError as exc:
            raise OperationsError(f"unknown lift {lift_id}") from exc
