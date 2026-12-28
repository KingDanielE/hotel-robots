import unittest

from app.domain.building import (
    BuildingConversionError,
    guest_floor_from_level,
    level_from_lift_floor,
    lift_floor_from_level,
)
from app.domain.constants import JobType, RobotKind
from app.domain.robots import Robot
from app.domain.rooms import RoomValidationError, parse_room


class BoundaryTests(unittest.TestCase):
    def test_room_valid_boundaries(self):
        self.assertEqual(parse_room("101").waypoint, "ROOM_101")
        self.assertEqual(parse_room("620").waypoint, "ROOM_620")

    def test_room_invalid_boundaries(self):
        for room in ("020", "701", "121", "621", "399", "", "abc", "3??", "3040"):
            with self.subTest(room=room):
                with self.assertRaises(RoomValidationError):
                    parse_room(room)

    def test_battery_threshold_boundaries(self):
        delivery_19 = Robot(id="d19", name="D19", kind=RobotKind.DELIVERY, battery_pct=19)
        delivery_20 = Robot(id="d20", name="D20", kind=RobotKind.DELIVERY, battery_pct=20)
        logistics_34 = Robot(id="l34", name="L34", kind=RobotKind.LOGISTICS, battery_pct=34)
        logistics_35 = Robot(id="l35", name="L35", kind=RobotKind.LOGISTICS, battery_pct=35)

        self.assertFalse(delivery_19.can_start(JobType.GUEST_DELIVERY)[0])
        self.assertTrue(delivery_20.can_start(JobType.GUEST_DELIVERY)[0])
        self.assertFalse(logistics_34.can_start(JobType.LOGISTICS_RUN)[0])
        self.assertTrue(logistics_35.can_start(JobType.LOGISTICS_RUN)[0])

    def test_robot_record_rejects_impossible_battery_and_level(self):
        with self.assertRaises(ValueError):
            Robot(id="bad", name="Bad", kind=RobotKind.DELIVERY, battery_pct=101)
        with self.assertRaises(ValueError):
            Robot(id="bad", name="Bad", kind=RobotKind.DELIVERY, current_level=8)

    def test_floor_level_valid_boundaries(self):
        self.assertEqual(level_from_lift_floor(0), 1)
        self.assertEqual(level_from_lift_floor(6), 7)
        self.assertEqual(lift_floor_from_level(1), 0)
        self.assertEqual(lift_floor_from_level(7), 6)

    def test_floor_level_invalid_boundaries(self):
        for floor in (-1, 7):
            with self.subTest(floor=floor):
                with self.assertRaises(BuildingConversionError):
                    level_from_lift_floor(floor)

        for level in (0, 8):
            with self.subTest(level=level):
                with self.assertRaises(BuildingConversionError):
                    lift_floor_from_level(level)

        with self.assertRaises(BuildingConversionError):
            guest_floor_from_level(1)


if __name__ == "__main__":
    unittest.main()
