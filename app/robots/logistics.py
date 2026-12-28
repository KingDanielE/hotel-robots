"""Logistics robot simulator."""

from typing import Optional
from app.domain.robots import validate_battery

from app.domain.building import GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL
from app.domain.constants import RobotKind
from app.robots.errors import InvalidPoint, RobotBlocked, RobotBusy, RobotLost, RobotOffline, RobotRejected
from app.robots.models import MoveResult, RobotRuntimeState, RobotStatus

GROUND_LOGISTICS_POINTS = {"DOCK", "STORE", "LAUNDRY", "LIFT"}
GUEST_LOGISTICS_POINTS = {"SERVICE_ROOM", "LIFT"}


class LogisticsRobotSimulator:
    """Simulator for the logistics cart vendor API."""

    def __init__(
        self,
        robot_id: str = "logistics_1",
        name: str = "Logistics",
        *,
        charge_pct: int = 100,
        move_duration_s: float = 3.0,
    ) -> None:
        self.robot_id = robot_id
        self.name = name
        self.level = 1
        self.point = "DOCK"
        self.charge_pct = validate_battery(charge_pct)
        self.crossing_guard = None
        self.crossing_uncertain = False
        self.laden = False
        self.inside_lift = False
        self.selected_lift_id: Optional[str] = None
        self.occupied_lift_id: Optional[str] = None
        self.state = RobotRuntimeState.IDLE
        self.current_job_id: Optional[str] = None
        self.fault_reason: Optional[str] = None
        self.doors_open_level: Optional[int] = None

        self.move_duration_s = move_duration_s
        self._target_point: Optional[str] = None
        self._move_remaining_s = 0.0
        self._hold_remaining_s = 0.0

    def move_to(self, point: str) -> MoveResult:
        point = point.upper()
        self._ensure_can_move()
        if self.inside_lift:
            raise RobotRejected("robot must alight before moving to a route point")
        if point.startswith("ROOM_"):
            raise InvalidPoint("logistics robot cannot move to guest room doors")
        if point not in self.valid_points_for_level(self.level):
            raise InvalidPoint(f"{point} is not available on level {self.level}")
        self._target_point = point
        self._move_remaining_s = self.move_duration_s
        self.state = RobotRuntimeState.MOVING
        return MoveResult(True, "accepted")

    def where(self) -> dict:
        return {
            "level": self.level,
            "point": self.point,
            "busy": self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.HOLDING),
            "charge_pct": self.charge_pct,
            "laden": self.laden,
        }

    def robot_status(self) -> RobotStatus:
        return RobotStatus(
            robot_id=self.robot_id,
            name=self.name,
            kind=RobotKind.LOGISTICS,
            state=self.state,
            battery_pct=self.charge_pct,
            level=self.level,
            point=self.point,
            busy=self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.HOLDING),
            laden=self.laden,
            inside_lift=self.inside_lift,
            current_job_id=self.current_job_id,
            fault_reason=self.fault_reason,
            extra={"selected_lift_id": self.selected_lift_id,
                "occupied_lift_id": self.occupied_lift_id},
        )

    def board(self) -> MoveResult:
        self._ensure_can_move()
        self._check_crossing()
        if self.inside_lift:
            raise RobotRejected("logistics robot is already inside a lift")
        if self.point != "LIFT":
            raise RobotRejected("logistics robot can board only from LIFT")
        if self.doors_open_level != self.level:
            raise RobotRejected("cannot board unless lift doors are open on current level")
        self.inside_lift = True
        return MoveResult(True, "boarded")

    def alight(self) -> MoveResult:
        self._ensure_can_move()
        self._check_crossing()
        if not self.inside_lift:
            raise RobotRejected("logistics robot is not inside a lift")
        if self.doors_open_level != self.level:
            raise RobotRejected("cannot alight unless lift doors are open on current level")
        self.inside_lift = False
        self.point = "LIFT"
        return MoveResult(True, "alighted")

    def hold(self, seconds: float) -> MoveResult:
        self._ensure_not_terminal_fault()
        if seconds < 0:
            raise ValueError("seconds must be non-negative")
        if self.state == RobotRuntimeState.BLOCKED:
            raise RobotBlocked(self.fault_reason or "robot is blocked")
        if self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.HOLDING):
            raise RobotBusy(f"cannot hold while {self.state.value}")
        self._hold_remaining_s = seconds
        self.state = RobotRuntimeState.HOLDING
        return MoveResult(True, "holding")

    def tick(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")

        if self.state == RobotRuntimeState.MOVING:
            self._move_remaining_s = max(0.0, self._move_remaining_s - seconds)
            if self._move_remaining_s == 0.0:
                self._complete_move()

        if self.state == RobotRuntimeState.HOLDING:
            self._hold_remaining_s = max(0.0, self._hold_remaining_s - seconds)
            if self._hold_remaining_s == 0.0:
                self.state = RobotRuntimeState.IDLE

    def force_arrive(self) -> None:
        if self.state != RobotRuntimeState.MOVING:
            raise RobotRejected("robot is not moving")
        self._move_remaining_s = 0.0
        self._complete_move()

    def carry_to_level(self, level: int) -> None:
        if level < GROUND_ROBOT_LEVEL or level > TOP_ROBOT_LEVEL:
            raise RobotRejected(f"level must be between {GROUND_ROBOT_LEVEL} and {TOP_ROBOT_LEVEL}")
        if not self.inside_lift:
            raise RobotRejected("robot can be carried to another level only while inside a lift")
        self.level = level
        self.point = "LIFT"
        self.inside_lift = True

    def mark_lift_doors_open(self, level: int) -> None:
        self.doors_open_level = level

    def mark_lift_doors_closed(self) -> None:
        self.doors_open_level = None

    def set_available(self) -> None:
        self.state = RobotRuntimeState.IDLE
        self.fault_reason = None

    def set_busy(self) -> None:
        self.state = RobotRuntimeState.HOLDING
        self._hold_remaining_s = 999999.0

    def set_battery(self, percent: int) -> None:
        self.charge_pct = validate_battery(percent)

    def _check_crossing(self) -> None:
        if self.crossing_guard:
            try:
                self.crossing_guard()
            except Exception:
                self.crossing_uncertain = self.inside_lift
                self.set_blocked("crossing authority lost; maintenance clearance required")
                raise

    def set_low_battery(self) -> None:
        self.set_battery(10)

    def set_blocked(self, reason: str) -> None:
        self.state = RobotRuntimeState.BLOCKED
        self.fault_reason = reason

    def set_stuck(self, reason: str) -> None:
        self.state = RobotRuntimeState.STUCK
        self.fault_reason = reason

    def set_offline(self, reason: str) -> None:
        self.state = RobotRuntimeState.OFFLINE
        self.fault_reason = reason

    def set_lost(self, reason: str) -> None:
        self.state = RobotRuntimeState.LOST
        self.fault_reason = reason

    def clear_fault(self) -> None:
        if self.state in (
            RobotRuntimeState.BLOCKED,
            RobotRuntimeState.STUCK,
            RobotRuntimeState.OFFLINE,
            RobotRuntimeState.LOST,
        ):
            self.set_available()

    def force_current_job_fail(self, reason: str) -> None:
        if not self.current_job_id:
            raise RobotRejected("robot has no current job to fail")
        self.set_stuck(reason)

    def assign_job(self, job_id: str, *, laden: bool = True) -> None:
        if self.current_job_id and self.current_job_id != job_id:
            raise RobotBusy(f"{self.name} already has job {self.current_job_id}")
        self.current_job_id = job_id
        self.laden = laden

    def clear_job(self, *, unloaded: bool = True) -> None:
        self.current_job_id = None
        if unloaded:
            self.laden = False

    @staticmethod
    def valid_points_for_level(level: int) -> set[str]:
        if level == GROUND_ROBOT_LEVEL:
            return set(GROUND_LOGISTICS_POINTS)
        if GROUND_ROBOT_LEVEL < level <= TOP_ROBOT_LEVEL:
            return set(GUEST_LOGISTICS_POINTS)
        return set()

    def _ensure_can_move(self) -> None:
        self._ensure_not_terminal_fault()
        if self.state == RobotRuntimeState.BLOCKED:
            raise RobotBlocked(self.fault_reason or "robot is blocked")
        if self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.HOLDING):
            raise RobotBusy(f"{self.name} is {self.state.value}")

    def _ensure_not_terminal_fault(self) -> None:
        if self.state == RobotRuntimeState.OFFLINE:
            raise RobotOffline(self.fault_reason or "robot is offline")
        if self.state == RobotRuntimeState.LOST:
            raise RobotLost(self.fault_reason or "robot is lost")
        if self.state == RobotRuntimeState.STUCK:
            raise RobotRejected(self.fault_reason or "robot is stuck")

    def _complete_move(self) -> None:
        target = self._target_point
        self._target_point = None
        if target:
            self.point = target
        self.charge_pct = max(0, self.charge_pct - 1)
        self.state = RobotRuntimeState.IDLE
