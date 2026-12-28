"""State-aware hard rules for dispatch and escalation."""

from dataclasses import dataclass, field
from typing import Optional

from app.domain.building import logistics_point_available, robot_level_has_manual_door
from app.domain.constants import JobSource, JobState, JobType, Priority, RobotKind, RobotState, Team
from app.domain.dispatch_rules import unsupported_delivery_reason, delivery_clarification
from app.domain.jobs import Job
from app.domain.rooms import RoomValidationError, parse_room
from app.domain.state import DuplicatePmsRequestError, SystemState


@dataclass(frozen=True)
class RuleDecision:
    allowed: bool
    action: str
    reason: str
    job_id: Optional[str] = None
    robot_id: Optional[str] = None
    team: Optional[Team] = None
    pms_status: Optional[str] = None
    audit_tags: list[str] = field(default_factory=list)


def decide_guest_delivery(
    state: SystemState,
    *,
    room_text: Optional[str],
    item_text: str,
    source: JobSource,
    priority: Priority = Priority.NORMAL,
    pms_request_id: Optional[str] = None,
    weight_kg: Optional[float] = None,
    is_hot: bool = False,
    is_open: bool = False,
    contains_alcohol: bool = False,
    requires_signature: bool = False,
    requires_id_check: bool = False,
    admit_only: bool = False,
) -> RuleDecision:
    if pms_request_id and state.has_pms_request(pms_request_id):
        return RuleDecision(
            allowed=False,
            action="duplicate_pms_request",
            reason=f"PMS request {pms_request_id} has already been processed",
            audit_tags=["pms_duplicate"],
        )

    if not room_text:
        return RuleDecision(
            allowed=False,
            action="ask_clarifying_question",
            reason="missing room; ask one short question before creating a job",
            team=Team.FRONT_DESK,
            audit_tags=["missing_room"],
        )

    if not item_text or not item_text.strip():
        return RuleDecision(
            allowed=False,
            action="ask_clarifying_question",
            reason="missing item; ask one short question before creating a job",
            team=Team.FRONT_DESK,
            audit_tags=["missing_item"],
        )

    try:
        room = parse_room(room_text)
    except RoomValidationError as exc:
        return RuleDecision(
            allowed=False,
            action="ask_clarifying_question",
            reason=str(exc),
            team=Team.FRONT_DESK,
            audit_tags=["invalid_room"],
        )

    unsupported_reason = unsupported_delivery_reason(
        item_text,
        weight_kg=weight_kg,
        is_hot=is_hot,
        is_open=is_open,
        contains_alcohol=contains_alcohol,
        requires_signature=requires_signature,
        requires_id_check=requires_id_check,
    )
    if unsupported_reason:
        if unsupported_reason == delivery_clarification(item_text) and unsupported_reason.startswith('Which'):
            return RuleDecision(allowed=False, action='ask_clarifying_question', reason=unsupported_reason,
                                team=Team.FRONT_DESK, audit_tags=['unknown_load'])
        if pms_request_id:
            state.mark_pms_processed(pms_request_id)
        return RuleDecision(
            allowed=False,
            action="reject",
            reason=unsupported_reason,
            team=Team.FRONT_DESK,
            pms_status="rejected" if source == JobSource.PMS else None,
            audit_tags=["unsupported_item"],
        )

    job = Job.guest_delivery(
        room=room.room,
        item_text=item_text,
        source=source,
        pms_request_id=pms_request_id,
        priority=priority,
    )

    try:
        state.add_job(job)
    except DuplicatePmsRequestError:
        return RuleDecision(
            allowed=False,
            action="duplicate_pms_request",
            reason=f"PMS request {pms_request_id} has already been processed",
            audit_tags=["pms_duplicate"],
        )

    if not room.robot_reachable:
        state.create_handoff(
            job_id=job.id,
            team=Team.HOUSEKEEPING,
            reason=room.unreachable_reason or "room is not robot reachable",
            pms_status_required="accepted" if source == JobSource.PMS else None,
        )
        return RuleDecision(
            allowed=True,
            action="handoff_to_housekeeping",
            reason=job.failure_reason or "room is not robot reachable",
            job_id=job.id,
            team=Team.HOUSEKEEPING,
            pms_status="accepted" if source == JobSource.PMS else None,
            audit_tags=["manual_door", "human_handoff"],
        )

    eligible, ineligible_reasons = _eligible_robots(state, JobType.PMS_DELIVERY, RobotKind.DELIVERY)
    if eligible and not admit_only:
        robot = eligible[0]
        state.assign_robot(job.id, robot.id)
        return RuleDecision(
            allowed=True,
            action="assign_robot",
            reason=f"assigned {robot.name} to guest delivery",
            job_id=job.id,
            robot_id=robot.id,
            pms_status="accepted" if source == JobSource.PMS else None,
            audit_tags=["guest_delivery", "robot_assigned"],
        )

    if priority == Priority.URGENT and not admit_only:
        return handoff_urgent_unserved_delivery(state, job, ineligible_reasons)

    reason = "waiting for an eligible delivery robot"
    if ineligible_reasons:
        reason += f": {'; '.join(ineligible_reasons)}"
    state.queue_job(job, reason)
    return RuleDecision(
        allowed=True,
        action="queue_job",
        reason=reason,
        job_id=job.id,
        pms_status="accepted" if source == JobSource.PMS else None,
        audit_tags=["queued", "no_robot"],
    )


def handoff_urgent_unserved_delivery(state: SystemState, job: Job,
                                     ineligible_reasons: list[str]) -> RuleDecision:
    """An urgent guest request cannot wait for an unavailable delivery fleet."""
    reason = "urgent delivery has no eligible delivery robot; housekeeping must serve the guest"
    if ineligible_reasons:
        reason += f": {'; '.join(ineligible_reasons)}"
    state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason=reason,
        pms_status_required="accepted" if job.source == JobSource.PMS else None)
    return RuleDecision(allowed=True, action="handoff_to_housekeeping", reason=reason,
        job_id=job.id, team=Team.HOUSEKEEPING,
        pms_status="accepted" if job.source == JobSource.PMS else None,
        audit_tags=["urgent", "no_eligible_delivery_robot", "human_handoff"])


def decide_logistics_run(
    state: SystemState,
    *,
    source: JobSource,
    origin_point: str,
    destination_point: str,
    target_level: int,
    load_description: str,
    origin_level: int = 1,
    destination_level: Optional[int] = None,
    priority: Priority = Priority.NORMAL,
    admit_only: bool = False,
) -> RuleDecision:
    if source != JobSource.CHAT:
        return RuleDecision(
            allowed=False,
            action="reject",
            reason="logistics runs come from chat, never the PMS",
            pms_status="rejected" if source == JobSource.PMS else None,
            audit_tags=["invalid_logistics_source"],
        )

    origin_point = origin_point.upper().strip()
    destination_point = destination_point.upper().strip()

    if destination_point.startswith("ROOM_") or origin_point.startswith("ROOM_"):
        return RuleDecision(
            allowed=False,
            action="reject",
            reason="logistics robot cannot enter guest corridors or reach room doors",
            audit_tags=["logistics_room_rejected"],
        )

    logistics_endpoints = {"DOCK", "STORE", "LAUNDRY", "SERVICE_ROOM"}
    if origin_point not in logistics_endpoints or destination_point not in logistics_endpoints:
        return RuleDecision(
            allowed=False,
            action="reject",
            reason=(
                "logistics origin and destination must be DOCK, STORE, LAUNDRY, "
                "or SERVICE_ROOM"
            ),
            audit_tags=["invalid_logistics_point"],
        )

    if origin_point == destination_point and origin_level == (destination_level if destination_level is not None else target_level):
        return RuleDecision(
            allowed=False,
            action="reject",
            reason="logistics origin and destination must differ",
            audit_tags=["invalid_logistics_route"],
        )

    if not load_description or not load_description.strip():
        return RuleDecision(
            allowed=False,
            action="ask_clarifying_question",
            reason="missing load description; ask one short question before creating a job",
            audit_tags=["missing_load"],
        )

    resolved_destination_level = destination_level if destination_level is not None else target_level
    for label, level in (("origin level", origin_level), ("destination level", resolved_destination_level)):
        if not isinstance(level, int) or isinstance(level, bool) or level < 1 or level > 7:
            return RuleDecision(
                allowed=False,
                action="reject",
                reason=f"{label} must be between 1 and 7; got {level}",
                audit_tags=["invalid_level"],
            )

    if not logistics_point_available(origin_point, origin_level):
        return RuleDecision(
            allowed=False,
            action="reject",
            reason=f"{origin_point} is not available on origin level {origin_level}",
            audit_tags=["invalid_logistics_point_level"],
        )
    if not logistics_point_available(destination_point, resolved_destination_level):
        return RuleDecision(
            allowed=False,
            action="reject",
            reason=f"{destination_point} is not available on destination level {resolved_destination_level}",
            audit_tags=["invalid_logistics_point_level"],
        )

    job = Job.logistics_run(
        origin_point=origin_point,
        destination_point=destination_point,
        target_level=resolved_destination_level,
        load_description=load_description,
        origin_level=origin_level,
        destination_level=resolved_destination_level,
        priority=priority,
    )
    state.add_job(job)

    manual_levels = [
        level
        for level in {origin_level, resolved_destination_level}
        if robot_level_has_manual_door(level)
    ]
    if manual_levels:
        reason = (
            "logistics route uses a manual swing-door landing at robot level "
            + ", ".join(str(level) for level in sorted(manual_levels))
        )
        state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason=reason)
        return RuleDecision(
            allowed=True,
            action="handoff_to_housekeeping",
            reason=reason,
            job_id=job.id,
            team=Team.HOUSEKEEPING,
            audit_tags=["logistics", "manual_door", "human_handoff"],
        )

    eligible, ineligible_reasons = _eligible_robots(state, JobType.LOGISTICS_RUN, RobotKind.LOGISTICS)
    if eligible and not admit_only:
        robot = eligible[0]
        state.assign_robot(job.id, robot.id)
        return RuleDecision(
            allowed=True,
            action="assign_robot",
            reason=f"assigned {robot.name} to logistics run",
            job_id=job.id,
            robot_id=robot.id,
            audit_tags=["logistics", "robot_assigned"],
        )

    reason = "logistics robot is not eligible"
    if ineligible_reasons:
        reason += f": {'; '.join(ineligible_reasons)}"

    state.queue_job(job, reason)
    return RuleDecision(
        allowed=True,
        action="queue_job",
        reason=reason,
        job_id=job.id,
        audit_tags=["logistics", "queued"],
    )


def report_robot_failure(
    state: SystemState,
    *,
    robot_id: str,
    failure_state: RobotState,
    reason: str,
    related_lift_id: Optional[str] = None,
    floor: Optional[int] = None,
) -> list[RuleDecision]:
    robot = state.robots[robot_id]
    robot.state = failure_state
    decisions: list[RuleDecision] = []
    job_id = robot.current_job_id

    location_note = ""
    if related_lift_id and floor is not None:
        location_note = f" in lift {related_lift_id} at floor {floor}"
    elif related_lift_id:
        location_note = f" in lift {related_lift_id}"

    if job_id and job_id in state.jobs:
        job = state.jobs[job_id]
        if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and job.state not in {JobState.DONE, JobState.FAILED}:
            handoff_reason = f"robot {robot.name} is {failure_state.value}{location_note}: {reason}"
            state.create_handoff(
                job_id=job.id,
                team=Team.HOUSEKEEPING,
                reason=handoff_reason,
                related_robot_id=robot.id,
                related_lift_id=related_lift_id,
                pms_status_required="accepted" if job.source == JobSource.PMS else None,
            )
            decisions.append(
                RuleDecision(
                    allowed=True,
                    action="handoff_to_housekeeping",
                    reason=handoff_reason,
                    job_id=job.id,
                    robot_id=robot.id,
                    team=Team.HOUSEKEEPING,
                    pms_status="accepted" if job.source == JobSource.PMS else None,
                    audit_tags=["robot_failure", "delivery_handoff"],
                )
            )
        elif job.type in {JobType.LOGISTICS_RUN, JobType.RETURN_TO_DOCK} and job.state not in {JobState.DONE, JobState.FAILED, JobState.WITH_HUMAN}:
            failure_reason = f"logistics run interrupted by {failure_state.value}{location_note}: {reason}"
            job.fail(failure_reason)
            decisions.append(
                RuleDecision(
                    allowed=False,
                    action="failed",
                    reason=failure_reason,
                    job_id=job.id,
                    robot_id=robot.id,
                    audit_tags=["robot_failure", "logistics_failed"],
                )
            )

    maintenance_reason = f"recover {robot.name}: {reason}"
    if location_note:
        maintenance_reason = f"{maintenance_reason}{location_note}"
    if job_id in state.jobs:
        state.create_handoff(
            job_id=job_id,
            team=Team.MAINTENANCE,
            reason=maintenance_reason,
            related_robot_id=robot.id,
            related_lift_id=related_lift_id,
            update_job=False,
        )
    else:
        from app.domain.handoffs import Handoff
        if not any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE and h.reason == maintenance_reason and h.status.value != 'resolved' for h in state.handoffs.values()):
            handoff = Handoff(job_id=None, team=Team.MAINTENANCE, reason=maintenance_reason, related_robot_id=robot_id, related_lift_id=related_lift_id)
            state.handoffs[handoff.id] = handoff
    decisions.append(
        RuleDecision(
            allowed=True,
            action="handoff_to_maintenance",
            reason=maintenance_reason,
            job_id=job_id,
            robot_id=robot.id,
            team=Team.MAINTENANCE,
            audit_tags=["robot_failure", "maintenance"],
        )
    )
    return decisions


def _eligible_robots(state: SystemState, job_type: JobType, kind: RobotKind) -> tuple[list, list[str]]:
    eligible = []
    reasons: list[str] = []
    for robot in state.robots.values():
        if robot.kind != kind:
            continue
        allowed, reason = robot.can_start(job_type)
        if allowed and robot.state == RobotState.CHARGING and state.delivery_charging_hold(robot.id):
            allowed, reason = False, f'{robot.name} has unresolved charging ownership'
        if allowed:
            eligible.append(robot)
        elif reason:
            reasons.append(reason)
    return eligible, reasons
