import unittest
import threading

from app.domain.constants import JobSource, JobState, LiftReservationState, Priority, Team
from app.domain.hard_rules import decide_guest_delivery, decide_logistics_run
from app.domain.state import SystemState
from app.lifts import DoorState, LiftSnapshot, LiftUnavailable, ModeState, Motion
from app.orchestrator import LiftRideOrchestrator, LiftRideRequest
from app.robots.service import RobotService


class FakeRobotModeSession:
    def __init__(self, client, heartbeat_interval_s, acquire_timeout_s):
        self.client = client
        self.heartbeat_interval_s = heartbeat_interval_s
        self.acquire_timeout_s = acquire_timeout_s

    def __enter__(self):
        self.client.session_entered = True
        self.client.release_attempted = False
        self.client.heartbeat_interval_s = self.heartbeat_interval_s
        self.client.acquire_timeout_s = self.acquire_timeout_s
        return self.client

    def __exit__(self, exc_type, exc, traceback):
        self.client.release_robot_mode()
        return False


class FakeLiftClient:
    def __init__(self, lift_id="1"):
        self.lift_id = lift_id
        self.calls = []
        self.door_holds = []
        self.session_entered = False
        self.release_attempted = False
        self.unavailable_on_ensure = False
        self.unavailable_on_floor = None
        self.unsafe_floor = None
        self.current_floor = 0

    def snapshot(self):
        return self._snapshot(self.current_floor,
            mode_state=ModeState.PASSENGER if self.release_attempted else ModeState.ROBOT,
            control_enabled=not self.release_attempted)

    def ensure_available(self):
        self.calls.append(("ensure_available",))
        if self.unavailable_on_ensure:
            raise LiftUnavailable(f"lift {self.lift_id} is unavailable (status_flags=8)")
        return self._snapshot(0)

    def robot_mode_session(self, *, heartbeat_interval_s, acquire_timeout_s):
        self.calls.append(("robot_mode_session", heartbeat_interval_s, acquire_timeout_s))
        return FakeRobotModeSession(self, heartbeat_interval_s, acquire_timeout_s)

    def call_floor(self, floor):
        self.calls.append(("call_floor", floor))

    def wait_for_safe_door(self, floor):
        self.current_floor = floor
        self.calls.append(("wait_for_safe_door", floor))
        if self.unavailable_on_floor == floor:
            raise LiftUnavailable(f"lift {self.lift_id} became unavailable while travelling to floor {floor}")
        if self.unsafe_floor == floor:
            return self._snapshot(floor, door_state=DoorState.CLOSED)
        return self._snapshot(floor)

    def hold_door_for(self, seconds):
        self.calls.append(("hold_door_for", seconds))
        self.door_holds.append(seconds)

    def release_robot_mode(self):
        self.calls.append(("release_robot_mode",))
        self.release_attempted = True
        return self._snapshot(0, mode_state=ModeState.PASSENGER)

    def _snapshot(self, floor, *, door_state=DoorState.OPEN, mode_state=ModeState.ROBOT,
                  control_enabled=True):
        return LiftSnapshot(
            lift_id=self.lift_id,
            current_floor=floor,
            motion=Motion.IDLE,
            door_state=door_state,
            mode_state=mode_state,
            status_flags=0,
            car_position_cm=floor * 300,
            at_door_zone=True,
            control_enabled=control_enabled,
        )


def delivery_setup(room="304"):
    state = SystemState()
    robot_service = RobotService()
    decision = decide_guest_delivery(
        state,
        room_text=room,
        item_text="2 bath towels",
        source=JobSource.PMS,
        pms_request_id="req_ride",
    )
    return state, robot_service, decision


class LiftRideOrchestratorTests(unittest.TestCase):
    def test_successful_delivery_robot_ride_to_room(self):
        state, robot_service, decision = delivery_setup()
        lift = FakeLiftClient("1")
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=5,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
                final_destination="304",
            )
        )

        self.assertTrue(result.success)
        self.assertIsNone(result.failure_reason)
        self.assertTrue(lift.session_entered)
        self.assertTrue(lift.release_attempted)
        self.assertEqual([call for call in lift.calls if call[0] == "call_floor"], [("call_floor", 0), ("call_floor", 3)])
        self.assertEqual(len(lift.door_holds), 2)
        self.assertEqual(state.lift_reservations[result.reservation_id].state, LiftReservationState.RELEASED)
        self.assertEqual(state.jobs[decision.job_id].state, JobState.AT_DOOR)
        robot = robot_service.get("delivery_1")
        self.assertEqual(robot.physical_level, 4)
        self.assertEqual(robot.active_map_level, 4)
        self.assertEqual(robot.nearest_waypoint, "ROOM_304")
        self.assertFalse(robot.inside_lift)
        self.assertEqual(state.validate_invariants(), [])

    def test_successful_logistics_ride_does_not_switch_map(self):
        state = SystemState()
        robot_service = RobotService()
        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )
        lift = FakeLiftClient("1")
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=5,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
                final_destination="SERVICE_ROOM",
            )
        )

        self.assertTrue(result.success)
        robot = robot_service.get("logistics_1")
        self.assertEqual(robot.level, 4)
        self.assertEqual(robot.point, "SERVICE_ROOM")
        self.assertFalse(robot.inside_lift)
        self.assertFalse(hasattr(robot, "active_map_level"))
        self.assertEqual(state.lift_reservations[result.reservation_id].state, LiftReservationState.RELEASED)

    def test_existing_reservation_blocks_second_robot_and_is_not_released(self):
        state = SystemState()
        robot_service = RobotService()
        first = decide_guest_delivery(
            state,
            room_text="304",
            item_text="towels",
            source=JobSource.CHAT,
        )
        second = decide_guest_delivery(
            state,
            room_text="305",
            item_text="water",
            source=JobSource.CHAT,
        )
        existing = state.reserve_lift(
            lift_id="1",
            robot_id=first.robot_id,
            job_id=first.job_id,
            pickup_floor=0,
            destination_floor=3,
        )
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": FakeLiftClient("1")},
        )

        _, wake = state.lift_wait_observation('1')
        outcome = {}
        def run_second():
            outcome['result'] = orchestrator.run_ride(LiftRideRequest(
                job_id=second.job_id, robot_id=second.robot_id, lift_id='1',
                pickup_floor=0, destination_floor=3, destination_level=4))
        worker = threading.Thread(target=run_second, daemon=True)
        worker.start()
        self.assertTrue(wake.wait(2))
        self.assertEqual(state.lift_wait_projection('1')[0]['job_id'], second.job_id)
        self.assertEqual(state.lift_reservations[existing.id].state, LiftReservationState.RESERVED)
        self.assertEqual(state.jobs[second.job_id].state, JobState.ASSIGNED)
        state.release_lift_reservation(existing.id)
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertTrue(outcome['result'].success)

    def test_urgent_logistics_precedes_normal_delivery_after_owner_releases(self):
        state = SystemState()
        robots = RobotService()
        owner = decide_guest_delivery(state, room_text='304', item_text='towels', source=JobSource.CHAT)
        normal = decide_guest_delivery(state, room_text='305', item_text='water', source=JobSource.CHAT)
        urgent = decide_logistics_run(state, source=JobSource.CHAT, origin_point='STORE',
            destination_point='SERVICE_ROOM', target_level=4, load_description='linens',
            priority=Priority.URGENT)
        existing = state.reserve_lift(lift_id='1', robot_id=owner.robot_id, job_id=owner.job_id,
            pickup_floor=0, destination_floor=3)
        orchestrator = LiftRideOrchestrator(state=state, robot_service=robots,
            lift_clients={'1': FakeLiftClient('1')}, robot_step_s=5)
        outcomes = {}
        def ride(name, decision, destination):
            outcomes[name] = orchestrator.run_ride(LiftRideRequest(job_id=decision.job_id,
                robot_id=decision.robot_id, lift_id='1', pickup_floor=0,
                destination_floor=3, destination_level=4, final_destination=destination))
        workers = [threading.Thread(target=ride, args=('normal', normal, '305'), daemon=True),
            threading.Thread(target=ride, args=('urgent', urgent, 'SERVICE_ROOM'), daemon=True)]
        for worker in workers: worker.start()
        for _ in range(20):
            _, wake = state.lift_wait_observation('1')
            if len(state.lift_wait_projection('1')) == 2:
                break
            self.assertTrue(wake.wait(2))
        self.assertEqual([item['job_id'] for item in state.lift_wait_projection('1')],
            [urgent.job_id, normal.job_id])
        state.release_lift_reservation(existing.id)
        for worker in workers: worker.join(3)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertTrue(all(result.success for result in outcomes.values()))
        def grant_revision(job_id):
            return next(e.metadata['queue_revision'] for e in state.jobs[job_id].history
                if e.metadata.get('lift_queue_event') == 'granted')
        self.assertLess(grant_revision(urgent.job_id), grant_revision(normal.job_id))

    def test_reservation_is_retained_after_destination_lift_failure_with_robot_inside(self):
        state, robot_service, decision = delivery_setup()
        lift = FakeLiftClient("1")
        lift.unavailable_on_floor = 3
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=5,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
            )
        )

        self.assertFalse(result.success)
        self.assertTrue(lift.release_attempted)
        self.assertEqual(state.lift_reservations[result.reservation_id].state, LiftReservationState.RIDING)
        self.assertTrue(state.lift_reservations[result.reservation_id].active)
        self.assertEqual(state.jobs[decision.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[decision.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertEqual({handoff.team for handoff in state.handoffs.values()}, {Team.HOUSEKEEPING, Team.MAINTENANCE})

    def test_out_of_service_before_mode_creates_maintenance_and_housekeeping_handoffs(self):
        state, robot_service, decision = delivery_setup()
        lift = FakeLiftClient("1")
        lift.unavailable_on_ensure = True
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=5,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
            )
        )

        self.assertFalse(result.success)
        self.assertIn("unavailable", result.failure_reason)
        self.assertIsNone(result.reservation_id)
        self.assertFalse(state.active_lift_reservations())
        self.assertEqual(next(iter(state.lift_wait_requests.values())).status, 'cancelled')
        self.assertEqual(state.jobs[decision.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertEqual({handoff.team for handoff in state.handoffs.values()}, {Team.HOUSEKEEPING, Team.MAINTENANCE})

    def test_boarding_failure_escalates_and_releases(self):
        state, robot_service, decision = delivery_setup()
        lift = FakeLiftClient("1")
        lift.unsafe_floor = 0
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=5,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
            )
        )

        self.assertFalse(result.success)
        self.assertTrue(lift.release_attempted)
        self.assertEqual(state.lift_reservations[result.reservation_id].state, LiftReservationState.RELEASED)
        self.assertEqual(state.jobs[decision.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.robots[decision.robot_id].state.value, "stuck")

    def test_delivery_relocalization_timeout_fails_safely(self):
        state, robot_service, decision = delivery_setup()
        lift = FakeLiftClient("1")
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": lift},
            robot_step_s=1,
            robot_wait_timeout_s=2,
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=4,
            )
        )

        self.assertFalse(result.success)
        self.assertIn("post_ride_reconcile", result.failure_reason)
        self.assertTrue(lift.release_attempted)
        self.assertEqual(state.lift_reservations[result.reservation_id].state, LiftReservationState.RIDING)
        self.assertTrue(state.lift_reservations[result.reservation_id].active)
        self.assertEqual(state.jobs[decision.job_id].state, JobState.WITH_HUMAN)

    def test_destination_level_must_match_destination_floor(self):
        state, robot_service, decision = delivery_setup()
        orchestrator = LiftRideOrchestrator(
            state=state,
            robot_service=robot_service,
            lift_clients={"1": FakeLiftClient("1")},
        )

        result = orchestrator.run_ride(
            LiftRideRequest(
                job_id=decision.job_id,
                robot_id=decision.robot_id,
                lift_id="1",
                pickup_floor=0,
                destination_floor=3,
                destination_level=5,
            )
        )

        self.assertFalse(result.success)
        self.assertIn("maps to level 4", result.failure_reason)
        self.assertEqual(state.active_lift_reservations(), [])


if __name__ == "__main__":
    unittest.main()
