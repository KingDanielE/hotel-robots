import unittest

from app.robots.delivery import DeliveryRobotSimulator
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import RobotRuntimeState
from app.robots.service import RobotService


class RobotServiceTests(unittest.TestCase):
    def test_default_service_contains_all_three_robots(self):
        service = RobotService()

        self.assertEqual(list(service.robots), ["delivery_1", "delivery_2", "logistics_1"])

    def test_adapter_for_returns_matching_adapter(self):
        service = RobotService()

        self.assertEqual(service.adapter_for("delivery_1").kind.value, "delivery")
        self.assertEqual(service.adapter_for("logistics_1").kind.value, "logistics")

    def test_status_all_returns_dashboard_ready_records(self):
        service = RobotService()

        statuses = service.status_all()

        self.assertEqual(len(statuses), 3)
        self.assertIn("robot_id", statuses[0])
        self.assertIn("state", statuses[0])
        self.assertIn("battery_pct", statuses[0])

    def test_tick_advances_all_simulators(self):
        service = RobotService()
        delivery = service.get("delivery_1")
        logistics = service.get("logistics_1")
        self.assertIsInstance(delivery, DeliveryRobotSimulator)
        self.assertIsInstance(logistics, LogisticsRobotSimulator)

        delivery.goto("ELEV_WAIT")
        logistics.move_to("STORE")
        service.tick(10)

        self.assertEqual(delivery.nearest_waypoint, "ELEV_WAIT")
        self.assertEqual(logistics.point, "STORE")

    def test_fault_controls_mutate_robot_state(self):
        service = RobotService()

        service.fault_robot("delivery_1", "offline", "wifi down")
        self.assertEqual(service.get("delivery_1").state, RobotRuntimeState.OFFLINE)

        service.fault_robot("delivery_1", "clear")
        self.assertEqual(service.get("delivery_1").state, RobotRuntimeState.IDLE)

        service.fault_robot("delivery_1", "low_battery")
        self.assertEqual(service.get("delivery_1").battery_pct, 10)

    def test_lost_fault_is_reachable_for_logistics_too(self):
        service = RobotService()

        service.fault_robot("logistics_1", "lost", "navigation fault")

        self.assertEqual(service.get("logistics_1").state, RobotRuntimeState.LOST)

    def test_force_job_failure_stops_robot_and_keeps_goods_aboard(self):
        service = RobotService()
        service.assign_job("delivery_1", "job_1", laden=True)

        service.force_current_job_fail("delivery_1", "wheel fault")

        robot = service.get("delivery_1")
        self.assertEqual(robot.state, RobotRuntimeState.STUCK)
        self.assertEqual(robot.current_job_id, "job_1")
        self.assertTrue(robot.laden)


if __name__ == "__main__":
    unittest.main()
