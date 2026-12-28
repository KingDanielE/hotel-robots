"""Dispatch facade that chooses robot, queue, handoff, or rejection."""

from typing import Optional

from app.dispatch.models import DispatchAction, DispatchResult, GuestDeliveryRequest, LogisticsRequest
from app.domain.constants import JobSource, JobState, JobType, Priority, RobotKind, RobotState, Team
from app.domain.hard_rules import (RuleDecision, decide_guest_delivery, decide_logistics_run,
    handoff_urgent_unserved_delivery, report_robot_failure)
from app.domain.jobs import Job
from app.domain.state import SystemState
from app.robots.models import RobotRuntimeState
from app.robots.service import RobotService


class DispatchEngine:
    """Single application entry point for dispatch and escalation decisions."""

    def __init__(self, state: SystemState, robot_service: Optional[RobotService] = None) -> None:
        self.state = state
        self.robot_service = robot_service

    def dispatch_guest_delivery(self, request: GuestDeliveryRequest) -> DispatchResult:
        with self.state.lock:
            self.promote_queued_jobs()
            known_jobs = set(self.state.jobs)
            decision = decide_guest_delivery(
            self.state,
            room_text=request.room,
            item_text=request.item_text,
            source=request.source,
            priority=request.priority,
            pms_request_id=request.pms_request_id,
            weight_kg=request.weight_kg,
            is_hot=request.is_hot,
            is_open=request.is_open,
            contains_alcohol=request.contains_alcohol,
            requires_signature=request.requires_signature,
            requires_id_check=request.requires_id_check,
        )
            result = self._result_from_decision(decision, known_jobs)
            self._sync_assignment(result)
        result.add_event(
            "guest_delivery_decision",
            result.reason,
            {
                "source": request.source.value,
                "room": request.room,
                "priority": request.priority.value,
                "pms_request_id": request.pms_request_id,
            },
        )
        return result

    def dispatch_logistics(self, request: LogisticsRequest) -> DispatchResult:
        with self.state.lock:
            self.promote_queued_jobs()
            known_jobs = set(self.state.jobs)
            decision = decide_logistics_run(
            self.state,
            source=JobSource.CHAT,
            origin_point=request.origin_point,
            destination_point=request.destination_point,
            target_level=request.target_level,
            load_description=request.load_description,
            origin_level=request.origin_level,
            destination_level=request.destination_level,
            priority=request.priority,
        )
            result = self._result_from_decision(decision, known_jobs)
            self._sync_assignment(result)
        result.add_event(
            "logistics_decision",
            result.reason,
            {
                "origin_point": request.origin_point,
                "destination_point": request.destination_point,
                "target_level": request.target_level,
                "origin_level": request.origin_level,
                "destination_level": request.destination_level or request.target_level,
                "priority": request.priority.value,
                "requested_by": request.requested_by,
            },
        )
        return result

    def reject_pms_logistics(
        self,
        *,
        origin_point: str,
        destination_point: str,
        target_level: int,
        load_description: str,
    ) -> DispatchResult:
        decision = decide_logistics_run(
            self.state,
            source=JobSource.PMS,
            origin_point=origin_point,
            destination_point=destination_point,
            target_level=target_level,
            load_description=load_description,
        )
        result = self._result_from_decision(decision, set(self.state.jobs))
        result.add_event("pms_logistics_rejected", result.reason)
        return result

    def handle_robot_failure(
        self,
        robot_id: str,
        reason: str,
        *,
        failure_state: RobotState = RobotState.STUCK,
        lift_id: Optional[str] = None,
        floor: Optional[int] = None,
    ) -> list[DispatchResult]:
        with self.state.lock:
            self.state.cancel_lift_waits_for_robot(robot_id, 'robot_fault', reason)
            return self._handle_robot_failure_locked(robot_id, reason,
                failure_state=failure_state, lift_id=lift_id, floor=floor)

    def _handle_robot_failure_locked(
        self,
        robot_id: str,
        reason: str,
        *,
        failure_state: RobotState = RobotState.STUCK,
        lift_id: Optional[str] = None,
        floor: Optional[int] = None,
    ) -> list[DispatchResult]:
        if lift_id is None:
            reservation = next((r for r in self.state.active_lift_reservations() if r.robot_id == robot_id), None)
            if reservation:
                lift_id = reservation.lift_id
        if self.robot_service is not None:
            self._fault_simulator_robot(robot_id, failure_state, reason)

        decisions = report_robot_failure(
            self.state,
            robot_id=robot_id,
            failure_state=failure_state,
            reason=reason,
            related_lift_id=lift_id,
            floor=floor,
        )
        results = [self._result_from_decision(decision, set(self.state.jobs)) for decision in decisions]
        for result in results:
            result.add_event(
                "robot_failure",
                result.reason,
                {"robot_id": robot_id, "lift_id": lift_id, "floor": floor, "failure_state": failure_state.value},
            )
        return results

    def handle_lift_failure(self, lift_id: str, job_id: str, reason: str) -> list[DispatchResult]:
        with self.state.lock:
            self.state.cancel_lift_waits_for_lift(lift_id, 'lift_fault', reason)
            return self._handle_lift_failure_locked(lift_id, job_id, reason)

    def _handle_lift_failure_locked(self, lift_id: str, job_id: str, reason: str) -> list[DispatchResult]:
        results: list[DispatchResult] = []
        job = self.state.jobs[job_id]

        for reservation in list(self.state.active_lift_reservations()):
            if reservation.lift_id == lift_id and reservation.job_id == job_id:
                if not self._reservation_may_be_occupied(reservation):
                    self.state.release_lift_reservation(reservation.id)

        if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and job.state != JobState.WITH_HUMAN:
            handoff = self.state.create_handoff(
                job_id=job.id,
                team=Team.HOUSEKEEPING,
                reason=f"lift {lift_id} unavailable during delivery: {reason}",
                related_lift_id=lift_id,
                pms_status_required="accepted" if job.source == JobSource.PMS else None,
            )
            results.append(
                DispatchResult(
                    action=DispatchAction.HANDOFF,
                    reason=handoff.reason,
                    job_id=job.id,
                    handoff_id=handoff.id,
                    team=Team.HOUSEKEEPING,
                    pms_status="accepted" if job.source == JobSource.PMS else None,
                    audit_tags=["lift_failure", "delivery_handoff"],
                )
            )

        if job.type in {JobType.LOGISTICS_RUN, JobType.RETURN_TO_DOCK} and job.state != JobState.FAILED:
            job.fail(f"lift {lift_id} unavailable during logistics run: {reason}")

        maintenance = self.state.create_handoff(
            job_id=job.id,
            team=Team.MAINTENANCE,
            reason=f"inspect lift {lift_id}: {reason}",
            related_robot_id=job.assigned_robot_id,
            related_lift_id=lift_id,
            update_job=False,
        )
        results.append(
            DispatchResult(
                action=DispatchAction.HANDOFF,
                reason=maintenance.reason,
                job_id=job.id,
                robot_id=job.assigned_robot_id,
                handoff_id=maintenance.id,
                team=Team.MAINTENANCE,
                audit_tags=["lift_failure", "maintenance"],
            )
        )

        for result in results:
            result.add_event("lift_failure", result.reason, {"lift_id": lift_id, "job_id": job_id})
        return results

    def release_robot(self, job_id: str, *, unloaded: bool) -> Optional[str]:
        """Release a completed/abandoned assignment in both state models."""

        with self.state.lock:
            job = self.state.jobs[job_id]
            robot_id = job.assigned_robot_id
            if not robot_id:
                return None
            robot = self.state.robots[robot_id]
            if robot.current_job_id != job_id:
                return None
            if self.robot_service:
                simulator = self.robot_service.get(robot_id)
                if simulator.robot_status().inside_lift or simulator.crossing_uncertain:
                    return None
            if any(r.robot_id == robot_id for r in self.state.active_lift_reservations()):
                return None
            if any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE and h.status.value != 'resolved' for h in self.state.handoffs.values()):
                return None
            if self.robot_service is not None:
                simulator = self.robot_service.get(robot_id)
                if getattr(simulator, "current_job_id", None) == job_id:
                    self.robot_service.clear_job(robot_id, unloaded=unloaded)
                    status = simulator.robot_status()
                    robot.battery_pct = status.battery_pct
                    robot.current_level = status.level
                    robot.active_map_level = status.active_map_level
                    robot.nearest_waypoint = status.nearest_waypoint
                    robot.current_point = status.point
                    robot.laden = status.laden
            robot.current_job_id = None
            robot.laden = False if unloaded else robot.laden
            if robot.state not in {RobotState.STUCK, RobotState.OFFLINE, RobotState.LOST, RobotState.BLOCKED}:
                robot.state = RobotState.AVAILABLE
            return robot_id

    def promote_queued_jobs(self) -> list[DispatchResult]:
        """Assign eligible queued jobs, urgent first, without bypassing hard rules."""

        results: list[DispatchResult] = []
        with self.state.lock:
            queued = sorted(
                (job for job in self.state.jobs.values() if job.state == JobState.QUEUED),
                key=lambda job: (job.priority != Priority.URGENT, job.dispatch_sequence or 0, job.id),
            )
            for job in queued:
                kind = (
                    RobotKind.LOGISTICS
                    if job.type == JobType.LOGISTICS_RUN
                    else RobotKind.DELIVERY
                )
                candidates = []
                reasons = []
                for robot in self.state.robots.values():
                    if robot.kind != kind:
                        continue
                    allowed, reason = robot.can_start(job.type)
                    if allowed and robot.state == RobotState.CHARGING and self.state.delivery_charging_hold(robot.id):
                        allowed, reason = False, f'{robot.name} has unresolved charging ownership'
                    if allowed:
                        candidates.append(robot)
                    elif reason:
                        reasons.append(reason)

                if candidates:
                    robot = candidates[0]
                    self.state.assign_robot(job.id, robot.id)
                    result = DispatchResult(
                        action=DispatchAction.ASSIGNED,
                        reason=f"assigned queued job to {robot.name}",
                        job_id=job.id,
                        robot_id=robot.id,
                        pms_status="accepted" if job.source == JobSource.PMS else None,
                        audit_tags=["queue_promoted", "robot_assigned"],
                    )
                    self._sync_assignment(result)
                    result.add_event("queue_promoted", result.reason)
                    results.append(result)
                    continue

                if (job.priority == Priority.URGENT and
                    job.type in {JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY}):
                    decision = handoff_urgent_unserved_delivery(self.state, job, reasons)
                    result = self._result_from_decision(decision, set(self.state.jobs))
                    result.add_event("urgent_handoff", result.reason)
                    results.append(result)

        return results

    def _result_from_decision(self, decision: RuleDecision, known_jobs: set[str]) -> DispatchResult:
        action = _map_action(decision.action)
        handoff_id = self._latest_handoff_id(decision.job_id, decision.team)
        return DispatchResult(
            action=action,
            reason=decision.reason,
            job_id=decision.job_id,
            robot_id=decision.robot_id,
            handoff_id=handoff_id,
            team=decision.team,
            pms_status=decision.pms_status,
            created_job=bool(decision.job_id and decision.job_id not in known_jobs),
            audit_tags=list(decision.audit_tags),
        )

    def _latest_handoff_id(self, job_id: Optional[str], team: Optional[Team]) -> Optional[str]:
        if not job_id:
            return None
        matches = [
            handoff
            for handoff in self.state.handoffs.values()
            if handoff.job_id == job_id and (team is None or handoff.team == team)
        ]
        if not matches:
            return None
        matches.sort(key=lambda handoff: handoff.created_at)
        return matches[-1].id

    def _sync_assignment(self, result: DispatchResult) -> None:
        if not self.robot_service or result.action != DispatchAction.ASSIGNED or not result.job_id or not result.robot_id:
            return
        robot = self.robot_service.get(result.robot_id)
        if getattr(robot, "current_job_id", None) != result.job_id:
            job = self.state.jobs[result.job_id]
            self.robot_service.assign_job(
                result.robot_id,
                result.job_id,
                laden=job.type != JobType.LOGISTICS_RUN,
            )
            status = self.robot_service.get(result.robot_id).robot_status()
            self.state.robots[result.robot_id].laden = status.laden

    def _fault_simulator_robot(self, robot_id: str, failure_state: RobotState, reason: str) -> None:
        if failure_state == RobotState.OFFLINE:
            self.robot_service.fault_robot(robot_id, "offline", reason)
        elif failure_state == RobotState.LOST:
            self.robot_service.fault_robot(robot_id, "lost", reason)
        elif failure_state == RobotState.BLOCKED:
            self.robot_service.fault_robot(robot_id, "blocked", reason)
        else:
            self.robot_service.fault_robot(robot_id, "stuck", reason)

    def _reservation_may_be_occupied(self, reservation) -> bool:
        if self.robot_service is not None:
            try:
                simulator = self.robot_service.get(reservation.robot_id)
                if simulator.robot_status().inside_lift or simulator.crossing_uncertain:
                    return True
            except KeyError:
                pass
        return reservation.state.value in {"riding", "alighting"}


def _map_action(action: str) -> DispatchAction:
    if action == "assign_robot":
        return DispatchAction.ASSIGNED
    if action == "queue_job":
        return DispatchAction.QUEUED
    if action.startswith("handoff"):
        return DispatchAction.HANDOFF
    if action in {"reject", "front_desk_follow_up"}:
        return DispatchAction.REJECTED
    if action in {"ask_clarifying_question", "ask_front_desk"}:
        return DispatchAction.NEEDS_CLARIFICATION
    if action == "duplicate_pms_request":
        return DispatchAction.DUPLICATE
    return DispatchAction.FAILED
