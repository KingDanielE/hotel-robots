import unittest
import threading

from app.domain.constants import HandoffStatus, JobSource, JobState, JobType, LiftReservationState, RobotKind, Team
from app.domain.handoffs import Handoff
from app.domain.jobs import Job
from app.domain.lifts import InvalidLiftReservationTransition, LiftReservation
from app.domain.robots import Robot
from app.domain.state import DuplicatePmsRequestError, SystemState


class StateInvariantTests(unittest.TestCase):
    def test_duplicate_pms_request_id_is_blocked_by_add_job(self):
        state = SystemState()
        state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.PMS, pms_request_id="req_1"))

        with self.assertRaises(DuplicatePmsRequestError):
            state.add_job(Job.guest_delivery(room="305", item_text="water", source=JobSource.PMS, pms_request_id="req_1"))

    def test_duplicate_internal_job_id_is_blocked(self):
        state = SystemState()
        job = Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT)
        state.add_job(job)

        with self.assertRaises(ValueError):
            state.add_job(job)

    def test_assigned_job_without_robot_is_invalid(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        job.transition_to(JobState.ASSIGNED)

        errors = state.validate_invariants()

        self.assertTrue(any("has no robot" in error for error in errors))

    def test_with_human_job_without_team_or_handoff_is_invalid(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        job.transition_to(JobState.WITH_HUMAN)

        errors = state.validate_invariants()

        self.assertTrue(any("has no team or open handoff" in error for error in errors))

    def test_robot_cannot_be_assigned_to_two_active_jobs(self):
        state = SystemState()
        job_1 = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        job_2 = state.add_job(Job.guest_delivery(room="305", item_text="water", source=JobSource.CHAT))
        state.assign_robot(job_1.id, "delivery_1")

        with self.assertRaises(ValueError):
            state.assign_robot(job_2.id, "delivery_1")

    def test_invariant_catches_same_job_on_two_robots(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        state.robots["delivery_1"].current_job_id = job.id
        state.robots["delivery_2"].current_job_id = job.id

        errors = state.validate_invariants()

        self.assertTrue(any("assigned to robots" in error for error in errors))

    def test_reserve_lift_blocks_second_robot_in_same_car(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        state.reserve_lift(lift_id="1", robot_id="delivery_1", job_id=job.id, pickup_floor=0, destination_floor=3)

        with self.assertRaises(ValueError):
            state.reserve_lift(lift_id="1", robot_id="delivery_2", job_id=job.id, pickup_floor=0, destination_floor=3)

    def test_concurrent_reservations_are_atomic(self):
        state = SystemState()
        first = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        second = state.add_job(Job.guest_delivery(room="305", item_text="water", source=JobSource.CHAT))
        barrier = threading.Barrier(2)
        outcomes = []

        def reserve(robot_id, job_id):
            barrier.wait()
            try:
                state.reserve_lift(lift_id="1", robot_id=robot_id, job_id=job_id, pickup_floor=0, destination_floor=3)
                outcomes.append("reserved")
            except ValueError:
                outcomes.append("blocked")

        threads = [
            threading.Thread(target=reserve, args=("delivery_1", first.id)),
            threading.Thread(target=reserve, args=("delivery_2", second.id)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertEqual(sorted(outcomes), ["blocked", "reserved"])
        self.assertEqual(len(state.active_lift_reservations()), 1)

    def test_invariant_catches_multiple_active_reservations_for_same_lift(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        first = LiftReservation(lift_id="1", robot_id="delivery_1", job_id=job.id, pickup_floor=0, destination_floor=3)
        second = LiftReservation(lift_id="1", robot_id="delivery_2", job_id=job.id, pickup_floor=0, destination_floor=3)
        state.lift_reservations[first.id] = first
        state.lift_reservations[second.id] = second

        errors = state.validate_invariants()

        self.assertTrue(any("multiple active reservations" in error for error in errors))

    def test_invariant_catches_multiple_active_reservations_for_same_robot(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        first = LiftReservation(lift_id="1", robot_id="delivery_1", job_id=job.id, pickup_floor=0, destination_floor=3)
        second = LiftReservation(lift_id="2", robot_id="delivery_1", job_id=job.id, pickup_floor=0, destination_floor=3)
        state.lift_reservations[first.id] = first
        state.lift_reservations[second.id] = second

        errors = state.validate_invariants()

        self.assertTrue(any("multiple active lift reservations" in error for error in errors))

    def test_released_lift_reservation_does_not_block_new_reservation(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        reservation = state.reserve_lift(
            lift_id="1",
            robot_id="delivery_1",
            job_id=job.id,
            pickup_floor=0,
            destination_floor=3,
        )
        state.release_lift_reservation(reservation.id)

        next_reservation = state.reserve_lift(
            lift_id="1",
            robot_id="delivery_2",
            job_id=job.id,
            pickup_floor=0,
            destination_floor=3,
        )

        self.assertEqual(state.lift_reservations[reservation.id].state, LiftReservationState.RELEASED)
        self.assertEqual(next_reservation.robot_id, "delivery_2")

    def test_released_lift_reservation_cannot_be_reactivated(self):
        reservation = LiftReservation(
            lift_id="1",
            robot_id="delivery_1",
            job_id="job_1",
            pickup_floor=0,
            destination_floor=3,
        )
        reservation.transition_to(LiftReservationState.RELEASED)

        with self.assertRaises(InvalidLiftReservationTransition):
            reservation.transition_to(LiftReservationState.RESERVED)

    def test_completed_job_with_open_guest_handoff_is_invalid(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        job.transition_to(JobState.WITH_HUMAN)
        job.assigned_team = Team.HOUSEKEEPING
        state.handoffs["h1"] = Handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason="manual")
        job.transition_to(JobState.DONE)

        errors = state.validate_invariants()

        self.assertTrue(any("completed job" in error for error in errors))

    def test_completed_job_with_resolved_handoff_is_valid(self):
        state = SystemState()
        job = state.add_job(Job.guest_delivery(room="304", item_text="towels", source=JobSource.CHAT))
        handoff = state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason="manual")
        handoff.status = HandoffStatus.RESOLVED
        job.transition_to(JobState.DONE)

        self.assertEqual(state.validate_invariants(), [])

    def test_delivery_job_with_invalid_room_is_invalid(self):
        state = SystemState()
        job = Job(type=JobType.CHAT_DELIVERY, source=JobSource.CHAT, item_text="water", room="399")
        state.jobs[job.id] = job

        errors = state.validate_invariants()

        self.assertTrue(any("invalid room" in error for error in errors))

    def test_logistics_job_with_guest_room_is_invalid(self):
        state = SystemState()
        job = Job.logistics_run(
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )
        job.room = "304"
        state.add_job(job)

        errors = state.validate_invariants()

        self.assertTrue(any("must not have a guest room" in error for error in errors))

    def test_invariant_catches_missing_job_referenced_by_robot(self):
        state = SystemState()
        state.robots["delivery_1"].current_job_id = "missing"

        errors = state.validate_invariants()

        self.assertTrue(any("references missing job" in error for error in errors))

    def test_state_accepts_custom_robot_records(self):
        state = SystemState(robots={"d1": Robot(id="d1", name="D1", kind=RobotKind.DELIVERY)})

        self.assertEqual(list(state.robots), ["d1"])


if __name__ == "__main__":
    unittest.main()
