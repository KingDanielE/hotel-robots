import unittest

from app.dispatch import DispatchEngine, GuestDeliveryRequest
from app.domain.constants import JobSource, JobState, Priority, RobotState, Team
from app.domain.jobs import Job
from app.domain.state import SystemState
from app.jobs import JobService, JobServiceError
from app.robots.service import RobotService


class JobServiceTests(unittest.TestCase):
    def test_cancel_assigned_job_records_failure_and_retains_robot_cargo(self):
        state = SystemState()
        robot_service = RobotService()
        dispatch = DispatchEngine(state, robot_service)
        result = dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )

        job = JobService(state).cancel_job(result.job_id, "guest called back")

        self.assertEqual(job.state, JobState.FAILED)
        self.assertIn("cancelled", job.failure_reason)
        self.assertEqual(state.robots[result.robot_id].state, RobotState.BUSY)
        self.assertEqual(state.robots[result.robot_id].current_job_id, result.job_id)
        self.assertTrue(state.robots[result.robot_id].laden)

    def test_done_job_cannot_be_cancelled(self):
        state = SystemState()
        job = state.add_job(
            Job.guest_delivery(room="304", item_text="water", source=JobSource.CHAT)
        )
        job.transition_to(JobState.ASSIGNED)
        job.transition_to(JobState.AT_DOOR)
        job.transition_to(JobState.DONE)

        with self.assertRaises(JobServiceError):
            JobService(state).cancel_job(job.id)

    def test_change_queued_job_priority_and_room_with_validation(self):
        state = SystemState()
        job = state.queue_job(
            Job.guest_delivery(room="304", item_text="water", source=JobSource.CHAT),
            "test queue",
        )
        service = JobService(state)

        service.change_priority(job.id, Priority.URGENT)
        service.change_job(job.id, room="305", item_text="extra pillow")

        self.assertEqual(job.priority, Priority.URGENT)
        self.assertEqual(job.room, "305")
        self.assertEqual(job.item_text, "extra pillow")

    def test_change_reapplies_manual_floor_and_item_rules_atomically(self):
        state = SystemState()
        job = state.queue_job(
            Job.guest_delivery(room="304", item_text="water", source=JobSource.CHAT),
            "test queue",
        )
        service = JobService(state)

        with self.assertRaisesRegex(JobServiceError, "manual swing door"):
            service.change_job(job.id, room="218")
        with self.assertRaises(JobServiceError):
            service.change_job(job.id, room="305", item_text="ice bucket")

        self.assertEqual(job.room, "304")
        self.assertEqual(job.item_text, "water")

    def test_escalate_job_creates_handoff_record(self):
        state = SystemState()
        job = state.add_job(
            Job.guest_delivery(room="304", item_text="water", source=JobSource.CHAT)
        )

        handoff = JobService(state).escalate_job(job.id, Team.HOUSEKEEPING, "guest asked for human")

        self.assertEqual(handoff.team, Team.HOUSEKEEPING)
        self.assertEqual(state.jobs[job.id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.handoffs[handoff.id], handoff)


if __name__ == "__main__":
    unittest.main()
