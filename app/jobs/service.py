"""Deterministic job mutations that sit outside the chat model."""

from typing import Optional

from app.domain.building import GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL, robot_level_has_manual_door
from app.domain.constants import JobState, JobType, Priority, RobotState, Team
from app.domain.handoffs import Handoff
from app.domain.jobs import Job, utc_now
from app.domain.recovery import CancellationRecovery
from app.domain.dispatch_rules import unsupported_delivery_reason
from app.domain.rooms import RoomValidationError, parse_room
from app.domain.state import StateError, SystemState


class JobServiceError(ValueError):
    """Raised when a requested job mutation is not allowed."""


class JobService:
    """Small service for staff-controlled job changes.

    This service is intentionally boring: it validates state and records job
    history, but it does not decide dispatch. Dispatch stays in the hard-rule
    engine.
    """

    def __init__(self, state: SystemState) -> None:
        self.state = state

    def get_job(self, job_id: str) -> Job:
        try:
            return self.state.jobs[job_id]
        except KeyError as exc:
            raise JobServiceError(f"unknown job {job_id}") from exc

    def cancel_job(self, job_id: str, reason: str = "cancelled by staff", *, requested_by: str = 'staff') -> Job:
        with self.state.lock:
            job = self.get_job(job_id)
            if job.type == JobType.CANCELLATION_RECOVERY:
                raise JobServiceError('internal recovery cannot be cancelled as guest work')
            if job.cancelled_at is not None:
                return job
            if job.state not in {JobState.NEW, JobState.QUEUED, JobState.ASSIGNED, JobState.AT_DOOR}:
                raise JobServiceError(f"cannot cancel job {job_id} from state {job.state.value}")

            robot = self.state.robots.get(job.assigned_robot_id) if job.assigned_robot_id else None
            loading_event = next((event for event in reversed(job.history)
                if event.metadata.get('completion') == 'cart_loaded'), None)
            verified_cargo_origin = (job.type != JobType.LOGISTICS_RUN or
                (loading_event is not None and
                 loading_event.metadata.get('origin_point') == job.cargo_origin_point and
                 loading_event.metadata.get('origin_level') == job.cargo_origin_level))
            recovery = (CancellationRecovery(original_job_id=job.id, robot_id=robot.id,
                original_assignment_generation=robot.assignment_generation,
                requested_by=requested_by, reason=reason,
                origin_point=(job.cargo_origin_point if verified_cargo_origin else None),
                origin_level=(job.cargo_origin_level if verified_cargo_origin else None))
                if robot else None)
            job.cancelled_at = utc_now()
            job.cancelled_by = requested_by
            if recovery:
                job.cancellation_recovery_id = recovery.id
                self.state.cancellation_recoveries[recovery.id] = recovery
            job.fail(f"cancelled: {reason}")
            job.add_event("staff", "job cancelled", {"reason": reason,
                'recovery_id': recovery.id if recovery else None})
            removed_wait_ids = [request.id for request in self.state.lift_wait_requests.values()
                if request.job_id == job_id and request.status == 'waiting']
            self.state.cancel_lift_waits_for_job(job_id, 'job_cancelled', reason)
            if recovery and removed_wait_ids:
                self.state.recovery_event(recovery, 'original_wait_removed',
                    request_ids=removed_wait_ids)
            # Goods and assignment remain until staff confirms recovery.
            if robot:
                robot.state = RobotState.BUSY
                job.add_event("system", "assigned robot retained pending physical recovery",
                    {"robot_id": robot.id, "laden": robot.laden})
            return job

    def change_priority(self, job_id: str, priority: Priority) -> Job:
        with self.state.lock:
            self.state._ensure_lift_storage()
            if not isinstance(priority, Priority):
                raise JobServiceError('priority must be normal or urgent')
            job = self.get_job(job_id)
            if job.type == JobType.CANCELLATION_RECOVERY:
                raise JobServiceError('internal recovery priority is fixed at normal')
            if job.state in {JobState.DONE, JobState.FAILED}:
                raise JobServiceError(f"cannot change job {job_id} from state {job.state.value}")
            if not isinstance(job.priority, Priority):
                raise JobServiceError('stored job priority is invalid')
            old_priority = job.priority
            if old_priority == priority:
                return job
            before = {item['request_id']: item['position']
                for item in self.state.lift_wait_projection()}
            job.priority = priority
            job.updated_at = utc_now()
            job.add_event("staff", f"priority changed to {priority.value}",
                {"from": old_priority.value, "to": priority.value})
            self.state.record_lift_priority_change(job_id, old_priority, before)
            return job

    def change_job(
        self,
        job_id: str,
        *,
        room: Optional[str] = None,
        item_text: Optional[str] = None,
        load_description: Optional[str] = None,
        target_level: Optional[int] = None,
    ) -> Job:
        job = self.get_job(job_id)
        if job.type == JobType.CANCELLATION_RECOVERY:
            raise JobServiceError('internal recovery cannot be edited as guest work')
        if job.state not in {JobState.NEW, JobState.QUEUED}:
            raise JobServiceError(f"job {job_id} can only be changed before assignment")

        changes: dict[str, object] = {}
        parsed_room = None
        normalized_item = None
        normalized_load = None
        validated_target = None
        if room is not None:
            if job.type not in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY):
                raise JobServiceError("only delivery jobs can have a room")
            try:
                parsed = parse_room(room)
            except RoomValidationError as exc:
                raise JobServiceError(str(exc)) from exc
            if not parsed.robot_reachable:
                raise JobServiceError(parsed.unreachable_reason or "room is not robot reachable")
            parsed_room = parsed

        if item_text is not None:
            if not item_text.strip():
                raise JobServiceError("item_text cannot be empty")
            if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY):
                unsupported = unsupported_delivery_reason(item_text)
                if unsupported:
                    raise JobServiceError(unsupported)
            normalized_item = item_text.strip()

        if load_description is not None:
            if job.type != JobType.LOGISTICS_RUN:
                raise JobServiceError("only logistics jobs can have a load_description")
            if not load_description.strip():
                raise JobServiceError("load_description cannot be empty")
            normalized_load = load_description.strip()

        if target_level is not None:
            if job.type != JobType.LOGISTICS_RUN:
                raise JobServiceError("only logistics jobs can have a target_level")
            if not isinstance(target_level, int) or isinstance(target_level, bool):
                raise JobServiceError("target_level must be an integer")
            if target_level < GROUND_ROBOT_LEVEL or target_level > TOP_ROBOT_LEVEL:
                raise JobServiceError(
                    f"target_level must be between {GROUND_ROBOT_LEVEL} and {TOP_ROBOT_LEVEL}"
                )
            validated_target = target_level
            if robot_level_has_manual_door(target_level):
                raise JobServiceError('manual landing door requires housekeeping')
            valid = {'DOCK', 'STORE', 'LAUNDRY'} if target_level == 1 else {'SERVICE_ROOM'}
            if job.destination_point not in valid:
                raise JobServiceError('destination point is not present on target level')

        # Changes are staged until every field has passed hard validation, so
        # one invalid field cannot leave a partial update.
        if all(value is None for value in (room, item_text, load_description, target_level)):
            raise JobServiceError("no supported job changes were provided")

        if parsed_room is not None:
            job.room = parsed_room.room
            changes["room"] = parsed_room.room
        if item_text is not None:
            job.item_text = normalized_item
            changes["item_text"] = job.item_text
        if normalized_load is not None:
            job.load_description = normalized_load
            job.item_text = normalized_load
            changes["load_description"] = normalized_load
        if validated_target is not None:
            job.target_level = validated_target
            job.destination_level = validated_target
            changes["target_level"] = validated_target

        job.updated_at = utc_now()
        job.add_event("staff", "job changed", changes)
        return job

    def complete_job(self, job_id: str, *, completion: str) -> Job:
        with self.state.lock:
            job = self.get_job(job_id)
            if job.type in {JobType.RETURN_TO_DOCK, JobType.CANCELLATION_RECOVERY}:
                raise JobServiceError("dock returns complete only after verified robot arrival")
            expected = "cart_unloaded" if job.type == JobType.LOGISTICS_RUN else "guest_received"
            if completion != expected:
                raise JobServiceError(f"{job.type.value} must be completed with {expected}")
            if job.state not in {JobState.AT_DOOR, JobState.WITH_HUMAN}:
                raise JobServiceError(f"cannot complete job {job_id} from state {job.state.value}")
            job.transition_to(JobState.DONE, actor="staff",
                message="cart unloaded" if expected == "cart_unloaded" else "guest received delivery",
                metadata={"completion": completion})
            self.state.cancel_lift_waits_for_job(job_id, 'job_completed', 'staff completed job')
            for handoff in self.state.handoffs.values():
                if handoff.job_id == job_id and handoff.team != Team.MAINTENANCE:
                    handoff.resolve()
            return job

    def escalate_job(self, job_id: str, team: Team, reason: str) -> Handoff:
        if not reason.strip():
            raise JobServiceError("handoff reason is required")
        job = self.get_job(job_id)
        if job.state in {JobState.DONE, JobState.FAILED}:
            raise JobServiceError(f"cannot escalate job {job_id} from state {job.state.value}")
        if team == Team.MAINTENANCE:
            raise JobServiceError("maintenance handles machine faults, not routine job delivery")
        try:
            return self.state.create_handoff(job_id=job_id, team=team, reason=reason.strip())
        except (KeyError, StateError) as exc:
            raise JobServiceError(str(exc)) from exc

    def summarize_job(self, job_id: str) -> dict:
        return self.job_to_dict(self.get_job(job_id))

    def summarize_jobs(self) -> list[dict]:
        return [self.job_to_dict(job) for job in sorted(self.state.jobs.values(), key=lambda item: item.created_at)]

    def explain_decision(self, job_id: str) -> dict:
        job = self.get_job(job_id)
        handoffs = [
            handoff
            for handoff in self.state.handoffs.values()
            if handoff.job_id == job_id
        ]
        last_event = job.history[-1] if job.history else None
        return {
            "job": self.job_to_dict(job),
            "last_event": {
                "actor": last_event.actor,
                "message": last_event.message,
                "metadata": dict(last_event.metadata),
                "timestamp": last_event.timestamp.isoformat(),
            }
            if last_event
            else None,
            "handoffs": [self.handoff_to_dict(handoff) for handoff in handoffs],
            "history": [
                {
                    "actor": event.actor,
                    "message": event.message,
                    "metadata": dict(event.metadata),
                    "timestamp": event.timestamp.isoformat(),
                }
                for event in job.history
            ],
        }

    @staticmethod
    def job_to_dict(job: Job) -> dict:
        return {
            "job_id": job.id,
            "type": job.type.value,
            "source": job.source.value,
            "state": job.state.value,
            "priority": job.priority.value,
            "dispatch_sequence": job.dispatch_sequence,
            "batch_id": job.batch_id,
            "batch_input_index": job.batch_input_index,
            "room": job.room,
            "item_text": job.item_text,
            "origin_point": job.origin_point,
            "destination_point": job.destination_point,
            "origin_level": job.origin_level,
            "destination_level": job.destination_level,
            "target_level": job.target_level,
            "load_description": job.load_description,
            "parent_job_id": job.parent_job_id,
            "cancellation_recovery_id": job.cancellation_recovery_id,
            "cancelled_at": job.cancelled_at.isoformat() if job.cancelled_at else None,
            "cancelled_by": job.cancelled_by,
            "assigned_robot_id": job.assigned_robot_id,
            "assigned_team": job.assigned_team.value if job.assigned_team else None,
            "failure_reason": job.failure_reason,
            "pms_request_id": job.pms_request_id,
            "created_at": job.created_at.isoformat(),
            "updated_at": job.updated_at.isoformat(),
        }

    @staticmethod
    def handoff_to_dict(handoff: Handoff) -> dict:
        return {
            "handoff_id": handoff.id,
            "job_id": handoff.job_id,
            "team": handoff.team.value,
            "reason": handoff.reason,
            "status": handoff.status.value,
            "related_robot_id": handoff.related_robot_id,
            "related_lift_id": handoff.related_lift_id,
            "pms_status_required": handoff.pms_status_required,
            "created_at": handoff.created_at.isoformat(),
            "updated_at": handoff.updated_at.isoformat(),
        }
