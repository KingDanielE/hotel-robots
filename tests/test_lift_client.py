import unittest

from app.lifts import COIL_AT_DOOR_ZONE, DoorState, LiftClient, LiftSnapshot, ModeState, Motion


class LiftSnapshotTests(unittest.TestCase):
    def make_snapshot(self, **overrides):
        values = {
            "lift_id": "1",
            "current_floor": 3,
            "motion": Motion.IDLE,
            "door_state": DoorState.OPEN,
            "mode_state": ModeState.ROBOT,
            "status_flags": 0,
            "car_position_cm": 900,
            "at_door_zone": True,
            "control_enabled": True,
        }
        values.update(overrides)
        return LiftSnapshot(**values)

    def test_safe_crossing_requires_every_controller_signal(self):
        self.assertTrue(self.make_snapshot().safe_to_cross(3))
        self.assertFalse(self.make_snapshot(motion=Motion.UP).safe_to_cross(3))
        self.assertFalse(self.make_snapshot(door_state=DoorState.OPENING).safe_to_cross(3))
        self.assertFalse(self.make_snapshot(at_door_zone=False).safe_to_cross(3))
        self.assertFalse(self.make_snapshot(status_flags=8).safe_to_cross(3))
        self.assertFalse(self.make_snapshot(mode_state=ModeState.PASSENGER).safe_to_cross(3))
        self.assertFalse(self.make_snapshot(control_enabled=False).safe_to_cross(3))
        self.assertFalse(self.make_snapshot().safe_to_cross(4))

    def test_client_rejects_undocumented_or_read_only_addresses_before_http(self):
        client = LiftClient("1")

        with self.assertRaises(ValueError):
            client.read_register(0x99)
        with self.assertRaises(ValueError):
            client.write_coil(COIL_AT_DOOR_ZONE, 1)


if __name__ == "__main__":
    unittest.main()
