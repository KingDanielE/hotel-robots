import unittest

from app.domain.building import (
    guest_floor_from_level,
    level_from_lift_floor,
    lift_floor_from_level,
)
from app.domain.constants import JobSource, JobState, JobType, Priority, RobotKind, RobotState, Team
from app.domain.dispatch_rules import create_logistics_job, validate_guest_delivery_request
from app.domain.jobs import InvalidJobTransition, Job
from app.domain.robots import Robot, default_fleet
from app.domain.rooms import RoomValidationError, parse_room


class BuildingConversionTests(unittest.TestCase):
    def test_lift_floor_and_robot_level_conversions(self):
        self.assertEqual(level_from_lift_floor(0), 1)
        self.assertEqual(level_from_lift_floor(6), 7)
        self.assertEqual(lift_floor_from_level(1), 0)
        self.assertEqual(lift_floor_from_level(7), 6)
        self.assertEqual(guest_floor_from_level(4), 3)


class RoomTests(unittest.TestCase):
    def test_room_304_converts_to_guest_floor_lift_floor_level_and_waypoint(self):
        room = parse_room("304")

        self.assertEqual(room.room, "304")
        self.assertEqual(room.guest_floor, 3)
        self.assertEqual(room.lift_floor, 3)
        self.assertEqual(room.robot_level, 4)
        self.assertEqual(room.waypoint, "ROOM_304")
        self.assertTrue(room.robot_reachable)

    def test_malformed_room_is_invalid(self):
        with self.assertRaises(RoomValidationError):
            parse_room("3??")

    def test_room_on_nonexistent_floor_is_invalid(self):
        with self.assertRaises(RoomValidationError):
            parse_room("714")

    def test_room_index_out_of_range_is_invalid(self):
        with self.assertRaises(RoomValidationError):
            parse_room("399")

    def test_floor_2_room_is_valid_but_not_robot_reachable(self):
        room = parse_room("218")

        self.assertEqual(room.guest_floor, 2)
        self.assertFalse(room.robot_reachable)
        self.assertIn("manual swing door", room.unreachable_reason)


class JobTests(unittest.TestCase):
    def test_guest_delivery_job_records_creation_history(self):
        job = Job.guest_delivery(room="304", item_text="2 bath towels", source=JobSource.PMS, pms_request_id="req_2001")

        self.assertEqual(job.type, JobType.GUEST_DELIVERY)
        self.assertEqual(job.type, JobType.PMS_DELIVERY)
        self.assertEqual(job.type.value, "pms_delivery")
        self.assertEqual(job.state, JobState.NEW)
        self.assertEqual(job.room, "304")
        self.assertEqual(job.pms_request_id, "req_2001")
        self.assertEqual(len(job.history), 1)

    def test_allowed_transition_assigns_robot(self):
        job = Job.guest_delivery(room="304", item_text="2 bath towels", source=JobSource.PMS)

        job.assign_robot("delivery_1")

        self.assertEqual(job.state, JobState.ASSIGNED)
        self.assertEqual(job.assigned_robot_id, "delivery_1")

    def test_done_cannot_move_back_to_assigned(self):
        job = Job.guest_delivery(room="304", item_text="2 bath towels", source=JobSource.PMS)
        job.assign_robot("delivery_1")
        job.transition_to(JobState.AT_DOOR)
        job.transition_to(JobState.DONE)

        with self.assertRaises(InvalidJobTransition):
            job.transition_to(JobState.ASSIGNED)

    def test_handoff_sets_team_and_reason(self):
        job = Job.guest_delivery(room="218", item_text="toothbrush kit", source=JobSource.PMS)

        job.handoff_to(Team.HOUSEKEEPING, "manual door")

        self.assertEqual(job.state, JobState.WITH_HUMAN)
        self.assertEqual(job.assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(job.failure_reason, "manual door")


class RobotTests(unittest.TestCase):
    def test_default_fleet_has_two_delivery_robots_and_one_logistics_robot(self):
        fleet = default_fleet()

        self.assertEqual([robot.id for robot in fleet], ["delivery_1", "delivery_2", "logistics_1"])
        self.assertEqual([robot.kind for robot in fleet], [RobotKind.DELIVERY, RobotKind.DELIVERY, RobotKind.LOGISTICS])

    def test_delivery_robot_threshold_is_20_percent(self):
        robot = Robot(id="delivery_1", name="Delivery 1", kind=RobotKind.DELIVERY, battery_pct=19)

        allowed, reason = robot.can_start(JobType.GUEST_DELIVERY)

        self.assertFalse(allowed)
        self.assertIn("below 20% minimum", reason)

    def test_logistics_threshold_is_35_percent(self):
        robot = Robot(id="logistics_1", name="Logistics", kind=RobotKind.LOGISTICS, battery_pct=34)

        allowed, reason = robot.can_start(JobType.LOGISTICS_RUN)

        self.assertFalse(allowed)
        self.assertIn("below 35% minimum", reason)

    def test_logistics_robot_cannot_start_guest_delivery(self):
        robot = Robot(id="logistics_1", name="Logistics", kind=RobotKind.LOGISTICS, battery_pct=100)

        allowed, reason = robot.can_start(JobType.GUEST_DELIVERY)

        self.assertFalse(allowed)
        self.assertIn("cannot reach guest room doors", reason)

    def test_busy_robot_cannot_start_new_job(self):
        robot = Robot(
            id="delivery_1",
            name="Delivery 1",
            kind=RobotKind.DELIVERY,
            state=RobotState.BUSY,
            battery_pct=100,
        )

        allowed, reason = robot.can_start(JobType.GUEST_DELIVERY)

        self.assertFalse(allowed)
        self.assertIn("not available", reason)


class DispatchRuleTests(unittest.TestCase):
    def test_valid_guest_delivery_creates_job(self):
        decision = validate_guest_delivery_request(
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.PMS,
            pms_request_id="req_2001",
        )

        self.assertTrue(decision.accepted)
        self.assertEqual(decision.action, "create_job")
        self.assertIsNotNone(decision.job)
        self.assertEqual(decision.job.room, "304")

    def test_malformed_room_asks_front_desk_and_creates_no_job(self):
        decision = validate_guest_delivery_request(
            room_text="3??",
            item_text="Bottle of still water",
            source=JobSource.PMS,
        )

        self.assertFalse(decision.accepted)
        self.assertEqual(decision.action, "ask_front_desk")
        self.assertIsNone(decision.job)
        self.assertEqual(decision.team, Team.FRONT_DESK)

    def test_manual_door_room_goes_to_housekeeping(self):
        decision = validate_guest_delivery_request(
            room_text="218",
            item_text="Toothbrush kit",
            source=JobSource.PMS,
        )

        self.assertTrue(decision.accepted)
        self.assertEqual(decision.action, "handoff")
        self.assertEqual(decision.team, Team.HOUSEKEEPING)
        self.assertEqual(decision.job.state, JobState.WITH_HUMAN)
        self.assertEqual(decision.pms_status, "accepted")

    def test_unsupported_item_goes_to_front_desk_follow_up(self):
        decision = validate_guest_delivery_request(
            room_text="105",
            item_text="Ice bucket",
            source=JobSource.PMS,
            priority=Priority.URGENT,
        )

        self.assertFalse(decision.accepted)
        self.assertEqual(decision.action, "front_desk_follow_up")
        self.assertEqual(decision.team, Team.FRONT_DESK)
        self.assertEqual(decision.pms_status, "rejected")

    def test_create_logistics_job_uses_chat_source(self):
        job = create_logistics_job(
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertEqual(job.type, JobType.LOGISTICS_RUN)
        self.assertEqual(job.source, JobSource.CHAT)
        self.assertEqual(job.origin_point, "STORE")
        self.assertEqual(job.destination_point, "SERVICE_ROOM")
        self.assertEqual(job.target_level, 4)


if __name__ == "__main__":
    unittest.main()
