import unittest

from app.robots.errors import InvalidPoint, RobotBlocked, RobotLost, RobotOffline, RobotRejected
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import RobotRuntimeState


class LogisticsRobotSimulatorTests(unittest.TestCase):
    def test_starts_at_ground_dock(self):
        robot = LogisticsRobotSimulator()

        where = robot.where()

        self.assertEqual(where["level"], 1)
        self.assertEqual(where["point"], "DOCK")
        self.assertFalse(where["busy"])
        self.assertEqual(where["charge_pct"], 100)

    def test_move_to_store_succeeds_and_drains_battery(self):
        robot = LogisticsRobotSimulator(move_duration_s=2)

        robot.move_to("STORE")
        robot.tick(2)

        self.assertEqual(robot.where()["point"], "STORE")
        self.assertEqual(robot.where()["charge_pct"], 99)

    def test_move_to_room_door_rejects(self):
        robot = LogisticsRobotSimulator()

        with self.assertRaises(InvalidPoint):
            robot.move_to("ROOM_304")

    def test_board_requires_lift_point_and_open_doors(self):
        robot = LogisticsRobotSimulator()

        with self.assertRaises(RobotRejected):
            robot.board()

        robot.move_to("LIFT")
        robot.force_arrive()
        with self.assertRaises(RobotRejected):
            robot.board()

        robot.mark_lift_doors_open(1)
        robot.board()
        self.assertTrue(robot.inside_lift)

    def test_carry_to_level_updates_where_immediately(self):
        robot = LogisticsRobotSimulator()
        robot.move_to("LIFT")
        robot.force_arrive()
        robot.mark_lift_doors_open(1)
        robot.board()

        robot.carry_to_level(4)

        self.assertEqual(robot.where()["level"], 4)
        self.assertEqual(robot.where()["point"], "LIFT")

    def test_alight_requires_open_doors(self):
        robot = LogisticsRobotSimulator()
        robot.move_to("LIFT")
        robot.force_arrive()
        robot.mark_lift_doors_open(1)
        robot.board()
        robot.carry_to_level(4)

        robot.mark_lift_doors_closed()
        with self.assertRaises(RobotRejected):
            robot.alight()

        robot.mark_lift_doors_open(4)
        robot.alight()
        self.assertFalse(robot.inside_lift)

    def test_cannot_move_to_route_point_from_inside_lift(self):
        robot = LogisticsRobotSimulator()
        robot.move_to("LIFT")
        robot.force_arrive()
        robot.mark_lift_doors_open(1)
        robot.board()

        with self.assertRaises(RobotRejected):
            robot.move_to("STORE")

    def test_lost_state_rejects_movement_but_keeps_known_level(self):
        robot = LogisticsRobotSimulator()
        robot.set_lost("navigation fault")

        with self.assertRaises(RobotLost):
            robot.move_to("STORE")
        self.assertEqual(robot.where()["level"], 1)

    def test_hold_makes_busy_until_tick_completes(self):
        robot = LogisticsRobotSimulator()

        robot.hold(10)
        robot.tick(5)
        self.assertTrue(robot.where()["busy"])
        robot.tick(5)
        self.assertFalse(robot.where()["busy"])
        self.assertEqual(robot.state, RobotRuntimeState.IDLE)

    def test_fault_states_reject_movement(self):
        robot = LogisticsRobotSimulator()

        robot.set_offline("wifi down")
        with self.assertRaises(RobotOffline):
            robot.move_to("STORE")

        robot.clear_fault()
        robot.set_blocked("blocked")
        with self.assertRaises(RobotBlocked):
            robot.move_to("STORE")

        robot.clear_fault()
        robot.set_stuck("wheel fault")
        with self.assertRaises(RobotRejected):
            robot.move_to("STORE")


if __name__ == "__main__":
    unittest.main()
