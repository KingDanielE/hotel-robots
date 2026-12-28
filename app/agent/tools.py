"""Controlled tools exposed to the staff chat agent."""

from typing import Callable, Optional
from copy import deepcopy

from app.dispatch import DispatchAction, DispatchEngine, DispatchResult, GuestDeliveryRequest, LogisticsRequest
from app.dispatch.batch import BatchDispatchService
from app.domain.constants import JobSource, JobState, Priority, RobotState, Team
from app.domain.state import SystemState
from app.jobs import JobService, JobServiceError
from app.robots.service import RobotService


class AgentToolError(ValueError):
    """Raised when the agent calls a tool incorrectly."""


class AgentTools:
    def __init__(
        self,
        state: SystemState,
        dispatch: DispatchEngine,
        robot_service: RobotService,
        *,
        lift_status_provider: Optional[Callable[[], list[dict]]] = None,
        pms_status_reporter: Optional[Callable[[str], object]] = None,
        operations=None,
    ) -> None:
        self.operations = operations
        self.state = state
        self.dispatch = dispatch
        self.robot_service = robot_service
        self.jobs = JobService(state)
        self.batch = BatchDispatchService(state, dispatch, robot_service)
        self.lift_status_provider = lift_status_provider
        self.pms_status_reporter = pms_status_reporter
        self._tools: dict[str, Callable[..., dict]] = {
            "create_job_batch": self.create_job_batch,
            "create_guest_delivery": self.create_guest_delivery,
            "create_logistics_run": self.create_logistics_run,
            "cancel_job": self.cancel_job,
            "change_job": self.change_job,
            "change_job_priority": self.change_job_priority,
            "check_job_status": self.check_job_status,
            "check_fleet_status": self.check_fleet_status,
            "check_lift_status": self.check_lift_status,
            "list_handoffs": self.list_handoffs,
            "escalate_job": self.escalate_job,
            "report_robot_fault": self.report_robot_fault,
            "report_lift_fault": self.report_lift_fault,
            "explain_decision": self.explain_decision,
            "explain_operations_state": self.explain_operations_state,
            "complete_job": self.complete_job,
        }

    def tool_names(self) -> list[str]:
        return sorted(self._tools)

    def call(self, name: str, arguments: Optional[dict] = None, *, submission_context: Optional[dict] = None) -> dict:
        if name not in self._tools:
            raise AgentToolError(f"unknown tool {name}")
        try:
            if name == "create_job_batch":
                if not submission_context:
                    raise AgentToolError("batch submission context is required")
                return self.create_job_batch((arguments or {}).get("tasks"), submission_context=submission_context)
            return self._tools[name](**(arguments or {}))
        except (TypeError, ValueError, KeyError, JobServiceError) as exc:
            raise AgentToolError(str(exc)) from exc

    def create_job_batch(self, tasks, *, submission_context: dict) -> dict:
        return self.batch.create(tasks, conversation_id=submission_context["conversation_id"],
            client_message_id=submission_context["client_message_id"], slot=submission_context.get("slot", 0))

    def create_guest_delivery(
        self,
        *,
        room: Optional[str],
        item_text: str,
        source: str = "chat",
        priority: str = "normal",
        pms_request_id: Optional[str] = None,
        weight_kg: Optional[float] = None,
        is_hot: bool = False,
        is_open: bool = False,
        contains_alcohol: bool = False,
        requires_signature: bool = False,
        requires_id_check: bool = False,
    ) -> dict:
        if source == JobSource.PMS.value and not pms_request_id:
            raise AgentToolError("PMS deliveries require pms_request_id; staff-created deliveries use source 'chat'")
        result = self.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=_enum(JobSource, source, "source"),
                room=room,
                item_text=item_text,
                priority=_enum(Priority, priority, "priority"),
                pms_request_id=pms_request_id,
                weight_kg=weight_kg,
                is_hot=is_hot,
                is_open=is_open,
                contains_alcohol=contains_alcohol,
                requires_signature=requires_signature,
                requires_id_check=requires_id_check,
            )
        )
        return self._dispatch_result("create_guest_delivery", result)

    def create_logistics_run(
        self,
        *,
        origin_point: str,
        destination_point: str,
        target_level: int,
        load_description: str,
        origin_level: int = 1,
        destination_level: Optional[int] = None,
        priority: str = "normal",
        requested_by: str = "staff_chat",
    ) -> dict:
        result = self.dispatch.dispatch_logistics(
            LogisticsRequest(
                origin_point=origin_point,
                destination_point=destination_point,
                target_level=target_level,
                load_description=load_description,
                origin_level=origin_level,
                destination_level=destination_level,
                priority=_enum(Priority, priority, "priority"),
                requested_by=requested_by,
            )
        )
        return self._dispatch_result("create_logistics_run", result)

    def cancel_job(self, *, job_id: str, reason: str = "cancelled by staff chat") -> dict:
        if self.operations:
            return self.operations.cancel_job(job_id, reason=reason, requested_by='staff chat')
        job = self.jobs.cancel_job(job_id, reason=reason)
        if job.assigned_robot_id:
            recovery = self.state.cancellation_recoveries[job.cancellation_recovery_id]
            recovery.transition('manual_required')
            recovery.failure_reason = 'no operations recovery controller is configured'
            simulator = self.robot_service.get(job.assigned_robot_id)
            recovery.cargo_state = 'loaded' if simulator.robot_status().laden else 'empty'
            recovery.cargo_confirmation_required = recovery.cargo_state != 'empty'
            if recovery.cargo_confirmation_required:
                handoff = self.state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING,
                    reason='recover cancelled cargo: ' + reason,
                    related_robot_id=job.assigned_robot_id, update_job=False)
                recovery.housekeeping_handoff_id = handoff.id
        self._report_pms(job.id)
        return {
            "action": "cancelled",
            "job": self.jobs.job_to_dict(job),
            "state_changes": [{"type": "job_cancelled", "job_id": job.id, "reason": reason}],
        }

    def change_job(
        self,
        *,
        job_id: str,
        room: Optional[str] = None,
        item_text: Optional[str] = None,
        load_description: Optional[str] = None,
        target_level: Optional[int] = None,
    ) -> dict:
        job = self.jobs.get_job(job_id)
        moving = job.state in {JobState.ASSIGNED, JobState.AT_DOOR}
        if moving:
            # Validate a detached candidate before stopping or changing live work.
            candidate = deepcopy(job)
            candidate.state = JobState.NEW
            staged = SystemState(jobs={job_id: candidate})
            JobService(staged).change_job(job_id, room=room, item_text=item_text, load_description=load_description, target_level=target_level)
            if self.operations:
                self.operations._cancel_robot_workflow(job.assigned_robot_id, 'staff changed active work')
            self.robot_service.get(job.assigned_robot_id).set_busy()
            for field in ('room', 'item_text', 'load_description', 'target_level', 'destination_level'):
                setattr(job, field, getattr(candidate, field))
            self.state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason='staff changed active work; recover existing cargo and complete amended request', related_robot_id=job.assigned_robot_id)
        else:
            job = self.jobs.change_job(job_id, room=room, item_text=item_text, load_description=load_description, target_level=target_level)
        self._report_pms(job.id)
        return {
            "action": "changed",
            "job": self.jobs.job_to_dict(job),
            "state_changes": [{"type": "job_changed", "job_id": job.id}],
        }

    def change_job_priority(self, *, job_id: str, priority: str) -> dict:
        job = self.jobs.change_priority(job_id, _enum(Priority, priority, "priority"))
        dispatch_results = self.dispatch.promote_queued_jobs()
        for result in dispatch_results:
            if result.job_id:
                self._report_pms(result.job_id)
        return {
            "action": "priority_changed",
            "job": self.jobs.job_to_dict(job),
            "dispatch_results": [_result_to_dict(item) for item in dispatch_results],
            "state_changes": [
                {"type": "job_priority_changed", "job_id": job.id, "priority": job.priority.value},
                *self._dispatch_state_changes(dispatch_results),
            ],
        }

    def check_job_status(self, *, job_id: Optional[str] = None) -> dict:
        with self.state.lock:
            jobs = [self.jobs.summarize_job(job_id)] if job_id else self.jobs.summarize_jobs()
            if self.operations:
                for job in jobs:
                    job['recovery'] = self.operations.recovery.for_job(job['job_id'])
            return {"jobs": jobs, "lift_wait_queue": self.state.lift_wait_projection(), "state_changes": []}

    def check_fleet_status(self) -> dict:
        return {
            "domain_robots": [
                {
                    "robot_id": robot.id,
                    "name": robot.name,
                    "kind": robot.kind.value,
                    "state": robot.state.value,
                    "battery_pct": robot.battery_pct,
                    "current_level": robot.current_level,
                    "current_job_id": robot.current_job_id,
                    "active_map_level": robot.active_map_level,
                    "current_point": robot.current_point,
                    "charging": self.operations.delivery_charging_projection(robot.id)
                        if self.operations and robot.kind.value == 'delivery' else None,
                }
                for robot in self.state.robots.values()
            ],
            "simulator_robots": self.robot_service.status_all(),
            "open_jobs": [
                self.jobs.job_to_dict(job)
                for job in self.state.jobs.values()
                if job.state.value not in {"done", "failed"}
            ],
            "lift_wait_queue": self.state.lift_wait_projection(),
            "state_changes": [],
        }

    def check_lift_status(self) -> dict:
        if self.lift_status_provider is None:
            raise AgentToolError("lift status is not configured in this runtime")
        return {"lifts": self.lift_status_provider(), "state_changes": []}

    def list_handoffs(self) -> dict:
        return {
            "handoffs": [
                self.jobs.handoff_to_dict(handoff)
                for handoff in sorted(self.state.handoffs.values(), key=lambda item: item.created_at)
            ],
            "state_changes": [],
        }

    def escalate_job(self, *, job_id: str, team: str, reason: str) -> dict:
        handoff = self.jobs.escalate_job(job_id, _enum(Team, team, "team"), reason)
        self._report_pms(job_id)
        return {
            "action": "handoff",
            "handoff": self.jobs.handoff_to_dict(handoff),
            "state_changes": [
                {
                    "type": "handoff_created",
                    "job_id": job_id,
                    "handoff_id": handoff.id,
                    "team": handoff.team.value,
                }
            ],
        }

    def report_robot_fault(
        self,
        *,
        robot_id: str,
        reason: str,
        fault: str = "stuck",
        lift_id: Optional[str] = None,
        floor: Optional[int] = None,
    ) -> dict:
        results = self.dispatch.handle_robot_failure(
            robot_id,
            reason,
            failure_state=_robot_fault_state(fault),
            lift_id=lift_id,
            floor=floor,
        )
        if self.operations:
            self.operations._sync_robot_from_simulator(robot_id)
        for result in results:
            if result.job_id:
                self._report_pms(result.job_id)
        return self._dispatch_results("report_robot_fault", results)

    def report_lift_fault(self, *, lift_id: str, job_id: str, reason: str) -> dict:
        if self.operations:
            return self.operations.report_lift_fault(lift_id, job_id, reason)
        if lift_id not in {'1', '2'} or job_id not in self.state.jobs or not reason.strip():
            raise AgentToolError('valid lift, job, and fault reason are required')
        with self.state.lock:
            self.state.lift_routing_holds[lift_id] = reason.strip()
            affected = [item.job_id for item in self.state.lift_wait_requests.values()
                if item.lift_id == lift_id and item.status == 'waiting']
            incident = {'status': 'open', 'reason': reason.strip(), 'affected_job_ids': affected}
            self.state.lift_incidents[lift_id] = incident
            self.state.lift_health[lift_id] = {'status': 'operator_hold', 'reason': reason.strip()}
            self.state._next_lift_revision(lift_id)
        return {'action': 'report_lift_fault', 'incident': {'lift_id': lift_id, **incident},
            'job_id': job_id, 'job_state': self.state.jobs[job_id].state.value}

    def explain_decision(self, *, job_id: str) -> dict:
        explanation = self.jobs.explain_decision(job_id)
        if self.operations:
            explanation['recovery'] = self.operations.recovery.for_job(job_id)
        return {"explanation": explanation, "state_changes": []}

    def explain_operations_state(self) -> dict:
        """Return one consistent live-state view for operational summaries."""
        open_jobs = [
            self.jobs.job_to_dict(job)
            for job in self.state.jobs.values()
            if job.state.value not in {"done", "failed"}
        ]
        open_handoffs = [
            self.jobs.handoff_to_dict(handoff)
            for handoff in self.state.handoffs.values()
            if handoff.status.value != "resolved"
        ]
        simulator_statuses = {item["robot_id"]: item for item in self.robot_service.status_all()}
        robots = []
        for robot in self.state.robots.values():
            simulator = simulator_statuses.get(robot.id, {})
            robots.append(
                {
                    "robot_id": robot.id,
                    "state": robot.state.value,
                    "battery_pct": robot.battery_pct,
                    "current_level": robot.current_level,
                    "current_job_id": robot.current_job_id,
                    "fault_reason": simulator.get("fault_reason"),
                    "charging": self.operations.delivery_charging_projection(robot.id)
                        if self.operations and robot.kind.value == 'delivery' else None,
                }
            )
        lifts = self.lift_status_provider() if self.lift_status_provider else []
        failures = [
            {
                "source": "job",
                "job_id": job.id,
                "reason": job.failure_reason,
            }
            for job in self.state.jobs.values()
            if job.failure_reason
        ]
        failures.extend(
            {
                "source": "robot",
                "robot_id": robot["robot_id"],
                "reason": robot["fault_reason"],
            }
            for robot in robots
            if robot["fault_reason"]
        )
        failures.extend(
            {
                "source": "lift",
                "lift_id": lift.get("lift_id"),
                "reason": lift.get("error") or ", ".join(lift.get("status_flags", [])),
            }
            for lift in lifts
            if lift.get("error") or lift.get("status_flags")
        )
        return {
            "operations": {
                "counts": {
                    "open_jobs": len(open_jobs),
                    "open_handoffs": len(open_handoffs),
                    "faults": len(failures),
                },
                "jobs": open_jobs,
                "robots": robots,
                "lifts": lifts,
                "handoffs": open_handoffs,
                "failures": failures,
                "lift_wait_queue": self.state.lift_wait_projection(),
            },
            "state_changes": [],
        }

    def complete_job(self, *, job_id: str, completion: str) -> dict:
        if self.operations:
            result = self.operations.complete_job(job_id, completion)
            result['state_changes'] = [{'type': 'job_completed', 'job_id': job_id}]
            return result
        was_human = self.jobs.get_job(job_id).state == JobState.WITH_HUMAN
        job = self.jobs.complete_job(job_id, completion=completion)
        robot_id = None if was_human else self.dispatch.release_robot(job_id, unloaded=True)
        promoted = self.dispatch.promote_queued_jobs()
        self._report_pms(job_id)
        return {
            "action": "completed",
            "job": self.jobs.job_to_dict(job),
            "released_robot_id": robot_id,
            "dispatch_results": [_result_to_dict(item) for item in promoted],
            "state_changes": [
                {"type": "job_completed", "job_id": job_id, "completion": completion},
                *self._dispatch_state_changes(promoted),
            ],
        }

    def _dispatch_result(self, source: str, result: DispatchResult) -> dict:
        return self._dispatch_results(source, [result])

    def _dispatch_results(self, source: str, results: list[DispatchResult]) -> dict:
        result_dicts = [_result_to_dict(result) for result in results]
        changes = []
        for result in results:
            if result.job_id and result.created_job:
                changes.append({"type": "job_created", "job_id": result.job_id})
            if result.robot_id and result.action == DispatchAction.ASSIGNED:
                changes.append({"type": "robot_assigned", "job_id": result.job_id, "robot_id": result.robot_id})
            if result.handoff_id:
                changes.append(
                    {
                        "type": "handoff_created",
                        "job_id": result.job_id,
                        "handoff_id": result.handoff_id,
                        "team": result.team.value if result.team else None,
                    }
                )
        return {"source": source, "results": result_dicts, "state_changes": changes}

    @staticmethod
    def _dispatch_state_changes(results: list[DispatchResult]) -> list[dict]:
        changes = []
        for result in results:
            if result.action == DispatchAction.ASSIGNED:
                changes.append({"type": "robot_assigned", "job_id": result.job_id, "robot_id": result.robot_id})
            if result.handoff_id:
                changes.append({"type": "handoff_created", "job_id": result.job_id, "handoff_id": result.handoff_id, "team": result.team.value if result.team else None})
        return changes

    def _report_pms(self, job_id: str) -> None:
        if self.pms_status_reporter is not None:
            self.pms_status_reporter(job_id)


def _result_to_dict(result: DispatchResult) -> dict:
    return {
        "action": result.action.value,
        "reason": result.reason,
        "job_id": result.job_id,
        "robot_id": result.robot_id,
        "handoff_id": result.handoff_id,
        "team": result.team.value if result.team else None,
        "pms_status": result.pms_status,
        "created_job": result.created_job,
        "audit_tags": list(result.audit_tags),
        "events": [
            {
                "name": event.name,
                "message": event.message,
                "timestamp": event.timestamp.isoformat(),
                "metadata": dict(event.metadata),
            }
            for event in result.events
        ],
    }


def _enum(enum_cls, value: str, field_name: str):
    try:
        return enum_cls(value)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in enum_cls)
        raise AgentToolError(f"{field_name} must be one of: {allowed}") from exc


def _robot_fault_state(fault: str) -> RobotState:
    aliases = {
        "blocked": RobotState.BLOCKED,
        "stuck": RobotState.STUCK,
        "offline": RobotState.OFFLINE,
        "lost": RobotState.LOST,
    }
    try:
        return aliases[fault]
    except KeyError as exc:
        raise AgentToolError("fault must be one of: blocked, stuck, offline, lost") from exc
