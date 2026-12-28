import unittest

from app.dispatch import DispatchAction, DispatchEngine, GuestDeliveryRequest
from app.domain.constants import JobSource, JobState, LiftReservationState, RobotState, Team
from app.domain.jobs import Job
from app.domain.state import SystemState
from app.robots.models import RobotRuntimeState
from app.robots.service import RobotService


class DispatchFailureTests(unittest.TestCase):
    def make_assigned_delivery(self):
        state = SystemState()
        robot_service = RobotService()
        engine = DispatchEngine(state, robot_service)
        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.PMS,
                room="304",
                item_text="2 bath towels",
                pms_request_id="req_failure",
            )
        )
        return engine, state, robot_service, result

    def test_mid_job_robot_failure_sends_delivery_to_housekeeping_and_robot_to_maintenance(self):
        engine, state, robot_service, dispatch = self.make_assigned_delivery()

        results = engine.handle_robot_failure(
            dispatch.robot_id,
            "stopped by lift threshold",
            failure_state=RobotState.STUCK,
            lift_id="1",
            floor=3,
        )

        self.assertEqual([result.action for result in results], [DispatchAction.HANDOFF, DispatchAction.HANDOFF])
        self.assertEqual({result.team for result in results}, {Team.HOUSEKEEPING, Team.MAINTENANCE})
        self.assertEqual(state.jobs[dispatch.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[dispatch.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(state.robots[dispatch.robot_id].state, RobotState.STUCK)
        self.assertEqual(robot_service.get(dispatch.robot_id).state, RobotRuntimeState.STUCK)
        self.assertTrue(robot_service.get(dispatch.robot_id).laden)
        self.assertTrue(all(result.reason for result in results))

    def test_robot_lost_failure_syncs_simulator_and_escalates(self):
        engine, state, robot_service, dispatch = self.make_assigned_delivery()

        results = engine.handle_robot_failure(
            dispatch.robot_id,
            "wrong map after lift ride",
            failure_state=RobotState.LOST,
            lift_id="1",
            floor=4,
        )

        self.assertEqual(robot_service.get(dispatch.robot_id).state, RobotRuntimeState.LOST)
        self.assertEqual(state.robots[dispatch.robot_id].state, RobotState.LOST)
        self.assertEqual({result.team for result in results}, {Team.HOUSEKEEPING, Team.MAINTENANCE})

    def test_lift_failure_releases_active_reservation_and_creates_handoffs(self):
        engine, state, _robot_service, dispatch = self.make_assigned_delivery()
        reservation = state.reserve_lift(
            lift_id="1",
            robot_id=dispatch.robot_id,
            job_id=dispatch.job_id,
            pickup_floor=0,
            destination_floor=3,
        )

        results = engine.handle_lift_failure("1", dispatch.job_id, "out of service")

        self.assertEqual(state.lift_reservations[reservation.id].state, LiftReservationState.RELEASED)
        self.assertEqual({result.team for result in results}, {Team.HOUSEKEEPING, Team.MAINTENANCE})
        self.assertEqual(state.jobs[dispatch.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[dispatch.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertTrue(any("out of service" in result.reason for result in results))

    def test_waiting_job_failure_cannot_release_another_jobs_reservation(self):
        engine, state, _robot_service, owner = self.make_assigned_delivery()
        other = engine.dispatch_guest_delivery(GuestDeliveryRequest(
            source=JobSource.CHAT, room='305', item_text='water'))
        reservation = state.reserve_lift(lift_id='1', robot_id=owner.robot_id,
            job_id=owner.job_id, pickup_floor=0, destination_floor=3)
        engine.handle_lift_failure('1', other.job_id, 'controller fault')
        self.assertTrue(state.lift_reservations[reservation.id].active)
        self.assertEqual(state.lift_reservations[reservation.id].job_id, owner.job_id)

    def test_lift_failure_for_logistics_creates_maintenance_only(self):
        state = SystemState()
        robot_service = RobotService()
        engine = DispatchEngine(state, robot_service)
        job = state.add_job(
            Job.logistics_run(
                origin_point="STORE",
                destination_point="SERVICE_ROOM",
                target_level=4,
                load_description="fresh linens",
            )
        )
        state.assign_robot(job.id, "logistics_1")

        results = engine.handle_lift_failure("1", job.id, "inspection")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].team, Team.MAINTENANCE)
        self.assertEqual(results[0].action, DispatchAction.HANDOFF)
        self.assertEqual(state.jobs[job.id].state, JobState.FAILED)
        self.assertEqual(state.robots["logistics_1"].current_job_id, job.id)


if __name__ == "__main__":
    unittest.main()
