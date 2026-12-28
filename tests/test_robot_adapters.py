import unittest

from app.robots.adapters import DeliveryRobotAdapter, LogisticsRobotAdapter
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import RobotRuntimeState


class RobotAdapterTests(unittest.TestCase):
    def test_delivery_adapter_switches_map_after_lift_ride(self):
        robot = DeliveryRobotSimulator("delivery_1", "Delivery 1", relocalize_duration_s=1)
        adapter = DeliveryRobotAdapter(robot)

        adapter.go_to_lift_wait()
        robot.force_arrive()
        adapter.board_lift(doors_open=True)
        robot.force_arrive()
        adapter.after_lift_ride(4)

        self.assertEqual(robot.physical_level, 4)
        self.assertEqual(robot.active_map_level, 1)
        self.assertEqual(robot.state, RobotRuntimeState.RELOCALIZING)

        robot.tick(1)
        adapter.alight_lift(doors_open=True)
        robot.force_arrive()
        adapter.go_to_destination("304")
        robot.force_arrive()

        self.assertEqual(robot.active_map_level, 4)
        self.assertEqual(robot.nearest_waypoint, "ROOM_304")

    def test_logistics_adapter_does_not_map_switch_after_lift_ride(self):
        robot = LogisticsRobotSimulator(move_duration_s=1)
        adapter = LogisticsRobotAdapter(robot)

        adapter.go_to_lift_wait()
        robot.force_arrive()
        adapter.board_lift(doors_open=True)
        adapter.after_lift_ride(4)
        adapter.alight_lift(doors_open=True)
        adapter.go_to_destination("SERVICE_ROOM")
        robot.force_arrive()

        self.assertEqual(robot.where()["level"], 4)
        self.assertEqual(robot.where()["point"], "SERVICE_ROOM")

    def test_adapters_expose_normalized_status(self):
        delivery = DeliveryRobotAdapter(DeliveryRobotSimulator("delivery_1", "Delivery 1"))
        logistics = LogisticsRobotAdapter(LogisticsRobotSimulator())

        self.assertEqual(delivery.status().robot_id, "delivery_1")
        self.assertEqual(logistics.status().robot_id, "logistics_1")


if __name__ == "__main__":
    unittest.main()
