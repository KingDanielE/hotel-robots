"""Robot service registry for dashboard and orchestrator code."""

from typing import Union

from app.robots.adapters import DeliveryRobotAdapter, LogisticsRobotAdapter, RobotControlAdapter
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import RobotStatus

RobotSimulator = Union[DeliveryRobotSimulator, LogisticsRobotSimulator]


class RobotService:
    def __init__(self) -> None:
        self.robots: dict[str, RobotSimulator] = {
            "delivery_1": DeliveryRobotSimulator("delivery_1", "Delivery 1"),
            "delivery_2": DeliveryRobotSimulator("delivery_2", "Delivery 2"),
            "logistics_1": LogisticsRobotSimulator("logistics_1", "Logistics"),
        }

    def get(self, robot_id: str) -> RobotSimulator:
        return self.robots[robot_id]

    def status_all(self) -> list[dict]:
        return [self._status_for(robot).to_dict() for robot in self.robots.values()]

    def adapter_for(self, robot_id: str) -> RobotControlAdapter:
        robot = self.get(robot_id)
        if isinstance(robot, DeliveryRobotSimulator):
            return DeliveryRobotAdapter(robot)
        return LogisticsRobotAdapter(robot)

    def tick(self, seconds: float) -> None:
        for robot in self.robots.values():
            robot.tick(seconds)

    def fault_robot(self, robot_id: str, fault: str, reason: str = "") -> None:
        robot = self.get(robot_id)
        if fault == "available":
            robot.set_available()
        elif fault == "busy":
            robot.set_busy()
        elif fault == "low_battery":
            robot.set_low_battery()
        elif fault == "blocked":
            robot.set_blocked(reason or "blocked by fault control")
        elif fault == "stuck":
            robot.set_stuck(reason or "stuck by fault control")
        elif fault == "offline":
            robot.set_offline(reason or "offline by fault control")
        elif fault == "lost":
            robot.set_lost(reason or "lost by fault control")
        elif fault == "clear":
            robot.clear_fault()
        else:
            raise ValueError(f"unknown or unsupported fault {fault!r} for {robot_id}")

    def assign_job(self, robot_id: str, job_id: str, *, laden: bool = True) -> None:
        self.get(robot_id).assign_job(job_id, laden=laden)

    def clear_job(self, robot_id: str, *, unloaded: bool = True) -> None:
        self.get(robot_id).clear_job(unloaded=unloaded)

    def force_current_job_fail(self, robot_id: str, reason: str = "forced by fault control") -> None:
        # The simulator stops at its current physical position. assign_job()
        # set laden state, and this operation deliberately leaves it unchanged.
        self.get(robot_id).force_current_job_fail(reason)

    @staticmethod
    def _status_for(robot: RobotSimulator) -> RobotStatus:
        return robot.robot_status()
