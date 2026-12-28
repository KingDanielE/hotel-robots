"""Orchestrator-facing robot control adapters."""

from abc import ABC, abstractmethod
from typing import Optional

from app.domain.constants import RobotKind
from app.domain.rooms import parse_room
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.errors import RobotRejected
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import RobotStatus


class RobotControlAdapter(ABC):
    robot_id: str
    kind: RobotKind

    @abstractmethod
    def status(self) -> RobotStatus:
        raise NotImplementedError

    @abstractmethod
    def go_to_lift_wait(self, lift_id: str = "1") -> None:
        raise NotImplementedError

    @abstractmethod
    def board_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        raise NotImplementedError

    @abstractmethod
    def alight_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        raise NotImplementedError

    @abstractmethod
    def after_lift_ride(self, level: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def go_to_destination(self, destination: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def pause(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def resume(self) -> None:
        raise NotImplementedError


class DeliveryRobotAdapter(RobotControlAdapter):
    def __init__(self, robot: DeliveryRobotSimulator) -> None:
        self.robot = robot
        self.robot_id = robot.robot_id
        self.kind = RobotKind.DELIVERY

    def status(self) -> RobotStatus:
        return self.robot.robot_status()

    def go_to_lift_wait(self, lift_id: str = "1") -> None:
        self.robot.selected_lift_id = lift_id
        self.robot.goto("ELEV_WAIT")

    def board_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        if self.robot.selected_lift_id != lift_id:
            raise RobotRejected("selected lift changed before boarding")
        self._set_doors_from_flag(doors_open)
        self.robot.goto("ELEV_CAR")
        self.robot.occupied_lift_id = lift_id

    def alight_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        if self.robot.occupied_lift_id != lift_id:
            raise RobotRejected("robot occupies a different lift")
        self._set_doors_from_flag(doors_open)
        self.robot.goto("ELEV_WAIT")

    def after_lift_ride(self, level: int) -> None:
        self.robot.carry_to_level(level)
        self.robot.switch_map(level)

    def go_to_destination(self, destination: str) -> None:
        if destination.isdigit():
            destination = parse_room(destination).waypoint
        self.robot.goto(destination)

    def pause(self) -> None:
        self.robot.pause()

    def resume(self) -> None:
        self.robot.resume()

    def _set_doors_from_flag(self, doors_open: bool) -> None:
        if doors_open:
            self.robot.mark_lift_doors_open(self.robot.physical_level)
        else:
            self.robot.mark_lift_doors_closed()


class LogisticsRobotAdapter(RobotControlAdapter):
    def __init__(self, robot: LogisticsRobotSimulator) -> None:
        self.robot = robot
        self.robot_id = robot.robot_id
        self.kind = RobotKind.LOGISTICS

    def status(self) -> RobotStatus:
        return self.robot.robot_status()

    def go_to_lift_wait(self, lift_id: str = "1") -> None:
        self.robot.selected_lift_id = lift_id
        self.robot.move_to("LIFT")

    def board_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        if self.robot.selected_lift_id != lift_id:
            raise RobotRejected("selected lift changed before boarding")
        self._set_doors_from_flag(doors_open)
        self.robot.board()
        self.robot.occupied_lift_id = lift_id

    def alight_lift(self, doors_open: bool, lift_id: str = "1") -> None:
        if self.robot.occupied_lift_id != lift_id:
            raise RobotRejected("robot occupies a different lift")
        self._set_doors_from_flag(doors_open)
        self.robot.alight()

    def after_lift_ride(self, level: int) -> None:
        self.robot.carry_to_level(level)

    def go_to_destination(self, destination: str) -> None:
        self.robot.move_to(destination)

    def pause(self) -> None:
        raise NotImplementedError("logistics robot does not expose pause")

    def resume(self) -> None:
        raise NotImplementedError("logistics robot does not expose resume")

    def hold(self, seconds: float) -> None:
        self.robot.hold(seconds)

    def _set_doors_from_flag(self, doors_open: bool) -> None:
        if doors_open:
            self.robot.mark_lift_doors_open(self.robot.level)
        else:
            self.robot.mark_lift_doors_closed()
