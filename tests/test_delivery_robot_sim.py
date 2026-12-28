import unittest

from app.robots.delivery import DeliveryRobotSimulator
from app.robots.errors import InvalidWaypoint, RobotBlocked, RobotBusy, RobotLost, RobotOffline, RobotRejected
from app.robots.models import RobotRuntimeState


class DeliveryRobotSimulatorTests(unittest.TestCase):
    def test_starts_at_ground_dock_with_level_1_map(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")

        status = robot.robot_status()

        self.assertEqual(status.level, 1)
        self.assertEqual(status.active_map_level, 1)
        self.assertEqual(status.nearest_waypoint, "DOCK")
        self.assertEqual(status.state, RobotRuntimeState.IDLE)

    def test_goto_elev_wait_succeeds_and_drains_battery(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1", move_duration_s=2)

        result = robot.goto("ELEV_WAIT")
        robot.tick(1)
        self.assertEqual(robot.nearest_waypoint, "DOCK")
        robot.tick(1)

        self.assertTrue(result.accepted)
        self.assertEqual(robot.nearest_waypoint, "ELEV_WAIT")
        self.assertEqual(robot.battery_pct, 99)
        self.assertEqual(robot.state, RobotRuntimeState.IDLE)

    def test_room_waypoint_on_wrong_active_map_rejects(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")

        with self.assertRaises(InvalidWaypoint):
            robot.goto("ROOM_304")

    def test_goto_elev_car_requires_elev_wait_and_open_doors(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")

        with self.assertRaises(RobotRejected):
            robot.goto("ELEV_CAR")

        robot.goto("ELEV_WAIT")
        robot.force_arrive()
        with self.assertRaises(RobotRejected):
            robot.goto("ELEV_CAR")

        robot.mark_lift_doors_open(1)
        robot.goto("ELEV_CAR")
        robot.force_arrive()
        self.assertTrue(robot.inside_lift)
        self.assertEqual(robot.nearest_waypoint, "ELEV_CAR")

    def test_lift_ride_changes_physical_level_not_active_map(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")
        robot.goto("ELEV_WAIT")
        robot.force_arrive()
        robot.mark_lift_doors_open(1)
        robot.goto("ELEV_CAR")
        robot.force_arrive()

        robot.carry_to_level(4)

        self.assertEqual(robot.physical_level, 4)
        self.assertEqual(robot.active_map_level, 1)
        with self.assertRaises(InvalidWaypoint):
            robot.goto("ROOM_304")

    def test_switch_map_relocalizes_then_allows_room_waypoint(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1", relocalize_duration_s=5)
        robot.nearest_waypoint = "ELEV_CAR"
        robot.inside_lift = True
        robot.carry_to_level(4)

        robot.switch_map(4)
        self.assertEqual(robot.state, RobotRuntimeState.RELOCALIZING)
        robot.tick(5)

        self.assertEqual(robot.active_map_level, 4)
        self.assertEqual(robot.state, RobotRuntimeState.IDLE)
        robot.mark_lift_doors_open(4)
        robot.goto("ELEV_WAIT")
        robot.force_arrive()
        robot.goto("ROOM_304")
        robot.force_arrive()
        self.assertEqual(robot.nearest_waypoint, "ROOM_304")

    def test_switch_wrong_map_causes_lost(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1", relocalize_duration_s=1)
        robot.nearest_waypoint = "ELEV_CAR"
        robot.inside_lift = True
        robot.carry_to_level(4)

        robot.switch_map(5)
        robot.tick(1)

        self.assertEqual(robot.state, RobotRuntimeState.LOST)
        self.assertIn("physically on level 4", robot.fault_reason)

    def test_cannot_drive_from_inside_lift_without_alighting(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")
        robot.nearest_waypoint = "ELEV_CAR"
        robot.inside_lift = True

        with self.assertRaises(RobotRejected):
            robot.goto("DOCK")

    def test_cannot_be_carried_between_levels_outside_lift(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")

        with self.assertRaises(RobotRejected):
            robot.carry_to_level(4)

    def test_switch_map_rejects_while_moving(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")
        robot.goto("ELEV_WAIT")

        with self.assertRaises(RobotBusy):
            robot.switch_map(1)

    def test_fault_states_reject_movement(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1")

        robot.set_offline("wifi down")
        with self.assertRaises(RobotOffline):
            robot.goto("ELEV_WAIT")

        robot.clear_fault()
        robot.set_lost("bad map")
        with self.assertRaises(RobotLost):
            robot.goto("ELEV_WAIT")

        robot.clear_fault()
        robot.set_stuck("wheel fault")
        with self.assertRaises(RobotRejected):
            robot.goto("ELEV_WAIT")

    def test_blocked_movement_does_not_progress_until_cleared(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1", move_duration_s=5)
        robot.goto("ELEV_WAIT")
        robot.tick(1)
        robot.set_blocked("cart in hallway")
        robot.tick(10)

        self.assertEqual(robot.state, RobotRuntimeState.BLOCKED)
        self.assertEqual(robot.nearest_waypoint, "DOCK")
        with self.assertRaises(RobotBlocked):
            robot.resume()


if __name__ == "__main__":
    unittest.main()
