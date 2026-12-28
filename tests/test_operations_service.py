import unittest

from app.dispatch import GuestDeliveryRequest
from app.domain.constants import JobSource, JobState, RobotState
from app.lifts.client import (
    FLAG_OUT_OF_SERVICE,
    DoorState,
    LiftSnapshot,
    ModeState,
    Motion,
)
from app.operations import OperationsError, create_runtime
from app.agent.runner import HeuristicAgentModel
from app.pms.mock_service import MockPmsService


class FakeLiftClient:
    def __init__(self, lift_id: str, *, reachable: bool = True) -> None:
        self.lift_id = lift_id
        self.reachable = reachable
        self.flags = 0

    def snapshot(self) -> LiftSnapshot:
        if not self.reachable:
            raise ConnectionError("controller unavailable")
        return LiftSnapshot(
            lift_id=self.lift_id,
            current_floor=2,
            motion=Motion.IDLE,
            door_state=DoorState.CLOSED,
            mode_state=ModeState.PASSENGER,
            status_flags=self.flags,
            car_position_cm=720,
            at_door_zone=True,
            control_enabled=False,
        )

    def take_out_of_service(self, seconds: float) -> dict:
        self.flags |= FLAG_OUT_OF_SERVICE
        return {"lift": self.lift_id, "out_of_service_for_s": seconds}

    def restore(self) -> dict:
        self.flags &= ~FLAG_OUT_OF_SERVICE
        return {"lift": self.lift_id, "restored": True}


def make_runtime(*, second_lift_reachable: bool = True):
    return create_runtime(
        lift_clients={
            "1": FakeLiftClient("1"),
            "2": FakeLiftClient("2", reachable=second_lift_reachable),
        },
        agent_model=HeuristicAgentModel(),
        pms_service=MockPmsService(failure_rate=0, timeout_rate=0),
    )


class OperationsSnapshotTests(unittest.TestCase):
    def test_snapshot_contains_every_dashboard_surface(self):
        runtime = make_runtime()

        snapshot = runtime.operations.snapshot()

        self.assertEqual(len(snapshot["robots"]), 3)
        self.assertEqual(len(snapshot["lifts"]), 2)
        self.assertIn("jobs", snapshot)
        self.assertIn("handoffs", snapshot)
        self.assertIn("failures", snapshot)
        self.assertEqual(snapshot["health"]["status"], "healthy")

    def test_unreachable_lift_degrades_snapshot_without_failing_it(self):
        runtime = make_runtime(second_lift_reachable=False)

        snapshot = runtime.operations.snapshot()

        self.assertEqual(snapshot["health"]["status"], "degraded")
        self.assertFalse(snapshot["lifts"][1]["reachable"])
        self.assertEqual(snapshot["lifts"][1]["status"], "unreachable")
        self.assertTrue(any(item["id"] == "lift:2" for item in snapshot["failures"]))


class OperationsControlTests(unittest.TestCase):
    def test_low_battery_updates_simulator_and_dispatch_state(self):
        runtime = make_runtime()

        result = runtime.operations.set_robot_state("delivery_1", "low_battery")

        self.assertEqual(result["robot"]["battery_pct"], 10)
        self.assertEqual(runtime.state.robots["delivery_1"].battery_pct, 10)
        self.assertTrue(result["robot"]["in_sync"])

    def test_faulted_assigned_robot_uses_dispatch_handoffs(self):
        runtime = make_runtime()
        dispatched = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )

        result = runtime.operations.set_robot_state(dispatched.robot_id, "offline", "wifi lost")

        self.assertEqual(runtime.state.robots[dispatched.robot_id].state, RobotState.OFFLINE)
        self.assertEqual(runtime.state.jobs[dispatched.job_id].state, JobState.WITH_HUMAN)
        teams = {handoff.team.value for handoff in runtime.state.handoffs.values()}
        self.assertEqual(teams, {"housekeeping", "maintenance"})
        self.assertEqual(len(result["dispatch_results"]), 2)

    def test_force_current_job_failure_requires_job_and_reason(self):
        runtime = make_runtime()

        with self.assertRaisesRegex(OperationsError, "reason"):
            runtime.operations.force_current_job_fail("delivery_1", "")
        with self.assertRaisesRegex(OperationsError, "no current job"):
            runtime.operations.force_current_job_fail("delivery_1", "wheel fault")

        events = runtime.operation_audit.list_events()
        self.assertEqual(events[-1]["status"], "failed")

    def test_time_advance_ticks_robots_and_is_audited(self):
        runtime = make_runtime()
        delivery = runtime.robot_service.get("delivery_1")
        delivery.goto("ELEV_WAIT")

        result = runtime.operations.advance_time(10)

        self.assertEqual(result["simulated_time_s"], 10)
        self.assertEqual(delivery.nearest_waypoint, "ELEV_WAIT")
        self.assertTrue(any(event["action"] == "advance_simulated_time" and event["status"] == "succeeded"
                            for event in runtime.operation_audit.list_events()))
        runtime.operations.close()

    def test_lift_controls_read_back_and_record_before_after(self):
        runtime = make_runtime()

        stopped = runtime.operations.take_lift_out_of_service("1", 90)
        restored = runtime.operations.restore_lift("1")

        self.assertEqual(stopped["lift"]["status"], "out_of_service")
        self.assertEqual(restored["lift"]["status"], "available")
        events = runtime.operation_audit.list_events()
        self.assertEqual([item["status"] for item in events], ["succeeded", "succeeded"])
        self.assertIn("out_of_service", events[1]["before"]["status_flags"])

    def test_combined_audit_contains_agent_and_operator_records(self):
        runtime = make_runtime()
        runtime.agent_runner.handle_message("fleet status")
        runtime.operations.advance_time(5)

        events = runtime.operations.combined_audit()

        self.assertEqual({item["kind"] for item in events}, {"agent_turn", "operation"})

    def test_guest_received_button_completes_job_and_releases_robot(self):
        runtime = make_runtime()
        dispatched = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )
        job = runtime.state.jobs[dispatched.job_id]
        job.transition_to(JobState.AT_DOOR)

        result = runtime.operations.complete_job(job.id, "guest_received")

        self.assertEqual(result["job"]["state"], "done")
        self.assertIsNone(runtime.state.robots[dispatched.robot_id].current_job_id)
        self.assertFalse(runtime.robot_service.get(dispatched.robot_id).laden)

    def test_simulated_time_polls_seeded_pms_and_deduplicates(self):
        runtime = make_runtime()
        runtime.pms_service.failure_rate = 0
        runtime.pms_service.timeout_rate = 0

        first = runtime.operations.advance_time(60)
        runtime.operations.advance_time(15 * 60)

        self.assertGreaterEqual(first["pms"]["processed"], 1)
        self.assertEqual(sum(job.pms_request_id == "req_2001" for job in runtime.state.jobs.values()), 1)
        self.assertIn("req_2001", runtime.state.processed_pms_request_ids)


if __name__ == "__main__":
    unittest.main()
