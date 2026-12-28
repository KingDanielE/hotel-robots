"""Delivery robot simulator."""

from typing import Optional
from app.domain.robots import validate_battery

from app.domain.building import GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL, guest_level_waypoints
from app.domain.constants import DELIVERY_CHARGE_INTERVAL_US, RobotKind
from app.robots.errors import InvalidWaypoint, RobotBlocked, RobotBusy, RobotLost, RobotOffline, RobotRejected
from app.robots.models import MoveResult, RobotRuntimeState, RobotStatus


class DeliveryRobotSimulator:
    """Simulator for one delivery robot vendor API."""

    def __init__(
        self,
        robot_id: str,
        name: str,
        *,
        battery_pct: int = 100,
        move_duration_s: float = 2.0,
        relocalize_duration_s: float = 15.0,
    ) -> None:
        self.robot_id = robot_id
        self.name = name
        self.battery_pct = validate_battery(battery_pct)
        self.crossing_guard = None
        self.crossing_uncertain = False
        self.move_duration_s = move_duration_s
        self.relocalize_duration_s = relocalize_duration_s

        self.physical_level = 1
        self.active_map_level = 1
        self.nearest_waypoint = "DOCK"
        self.state = RobotRuntimeState.IDLE
        self.current_job_id: Optional[str] = None
        self.laden = False
        self.fault_reason: Optional[str] = None
        self.inside_lift = False
        self.selected_lift_id: Optional[str] = None
        self.occupied_lift_id: Optional[str] = None
        self.paused = False
        self.doors_open_level: Optional[int] = None

        self._target_waypoint: Optional[str] = None
        self._move_remaining_s = 0.0
        self._pending_map_level: Optional[int] = None
        self._relocalize_remaining_s = 0.0
        self._dock_charge_elapsed_us = 0
        self._charge_session_revision = 0

    def can_charge_at_dock(self) -> bool:
        return (self.physical_level == GROUND_ROBOT_LEVEL
                and self.active_map_level == GROUND_ROBOT_LEVEL
                and self.nearest_waypoint == "DOCK"
                and self.state in (RobotRuntimeState.IDLE, RobotRuntimeState.CHARGING)
                and self.current_job_id is None and not self.laden
                and self.fault_reason is None and not self.paused
                and not self.inside_lift and not self.crossing_uncertain
                and self.occupied_lift_id is None
                and self._target_waypoint is None and self._move_remaining_s <= 0
                and self._pending_map_level is None and self._relocalize_remaining_s <= 0
                and self.battery_pct < 100 and validate_battery(self.battery_pct) == self.battery_pct)

    def _stop_dock_charging(self) -> None:
        if self.state == RobotRuntimeState.CHARGING:
            self.state = RobotRuntimeState.IDLE
            self._charge_session_revision += 1

    def reconcile_dock_charging(self, allowed: bool) -> None:
        eligible = allowed and self.can_charge_at_dock()
        if eligible and self.state == RobotRuntimeState.IDLE:
            self.state = RobotRuntimeState.CHARGING
            self._charge_session_revision += 1
        elif not eligible:
            self._stop_dock_charging()

    def advance_dock_charge(self, elapsed_us: int) -> None:
        if isinstance(elapsed_us, bool) or not isinstance(elapsed_us, int) or elapsed_us < 0:
            raise ValueError("elapsed_us must be a nonnegative integer")
        if self.state != RobotRuntimeState.CHARGING or not self.can_charge_at_dock():
            return
        points, self._dock_charge_elapsed_us = divmod(
            self._dock_charge_elapsed_us + elapsed_us, DELIVERY_CHARGE_INTERVAL_US)
        self.battery_pct = min(100, self.battery_pct + points)
        if self.battery_pct == 100:
            self._dock_charge_elapsed_us = 0
            self._stop_dock_charging()

    def goto(self, waypoint: str) -> MoveResult:
        self._ensure_can_move()
        if waypoint == "ELEV_CAR" or (self.inside_lift and waypoint == "ELEV_WAIT"):
            self._check_crossing()
        if waypoint not in delivery_waypoints_for_level(self.active_map_level):
            raise InvalidWaypoint(f"{waypoint} is not on active map level {self.active_map_level}")

        if waypoint == "ELEV_CAR":
            if self.nearest_waypoint != "ELEV_WAIT":
                raise RobotRejected("goto(ELEV_CAR) is accepted only from ELEV_WAIT")
            if self.doors_open_level != self.physical_level:
                raise RobotRejected("cannot board lift unless doors are open on the robot's physical level")
            if self.active_map_level != self.physical_level:
                raise RobotLost("active map does not match physical level at lift threshold")

        if self.inside_lift and waypoint != "ELEV_WAIT":
            raise RobotRejected("robot must alight to ELEV_WAIT before driving anywhere else")

        if waypoint == "ELEV_WAIT" and self.nearest_waypoint == "ELEV_CAR":
            if not self.inside_lift:
                raise RobotRejected("robot is not inside the lift")
            if self.doors_open_level != self.physical_level:
                raise RobotRejected("cannot alight unless lift doors are open on the robot's physical level")
            if self.active_map_level != self.physical_level:
                raise RobotLost("active map must match physical level before alighting")

        if waypoint == "ELEV_CAR" or (self.inside_lift and waypoint == "ELEV_WAIT"):
            # Once motion is committed, even cancellation that changes state
            # before the next tick cannot prove the threshold is empty.
            self.crossing_uncertain = True
        self._stop_dock_charging()
        self._target_waypoint = waypoint
        self._move_remaining_s = self.move_duration_s
        self.state = RobotRuntimeState.MOVING
        self.paused = False
        return MoveResult(True, "accepted")

    def status(self) -> dict:
        return {
            "active_map_level": self.active_map_level,
            "nearest_waypoint": self.nearest_waypoint,
            "state": self.state.value,
            "battery_pct": self.battery_pct,
        }

    def robot_status(self) -> RobotStatus:
        return RobotStatus(
            robot_id=self.robot_id,
            name=self.name,
            kind=RobotKind.DELIVERY,
            state=self.state,
            battery_pct=self.battery_pct,
            level=self.physical_level,
            active_map_level=self.active_map_level,
            nearest_waypoint=self.nearest_waypoint,
            busy=self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.RELOCALIZING, RobotRuntimeState.HOLDING),
            laden=self.laden,
            inside_lift=self.inside_lift,
            current_job_id=self.current_job_id,
            fault_reason=self.fault_reason,
            extra={"paused": self.paused, "selected_lift_id": self.selected_lift_id,
                "occupied_lift_id": self.occupied_lift_id},
        )

    def pause(self) -> MoveResult:
        if self.state != RobotRuntimeState.MOVING:
            raise RobotRejected("can pause only while moving")
        self.paused = True
        return MoveResult(True, "paused")

    def resume(self) -> MoveResult:
        if self.state == RobotRuntimeState.BLOCKED:
            raise RobotBlocked(self.fault_reason or "robot is blocked")
        if self.state != RobotRuntimeState.MOVING:
            raise RobotRejected("can resume only while moving")
        self.paused = False
        return MoveResult(True, "resumed")

    def switch_map(self, level: int) -> MoveResult:
        if level < 1 or level > TOP_ROBOT_LEVEL:
            raise RobotRejected(f"level must be between 1 and {TOP_ROBOT_LEVEL}")
        self._ensure_not_terminal_fault()
        if self.state == RobotRuntimeState.BLOCKED:
            raise RobotBlocked(self.fault_reason or "robot is blocked")
        if self.state not in (RobotRuntimeState.IDLE, RobotRuntimeState.CHARGING):
            raise RobotBusy(f"cannot switch map while {self.state.value}")
        self._stop_dock_charging()
        self._pending_map_level = level
        self._relocalize_remaining_s = self.relocalize_duration_s
        self.state = RobotRuntimeState.RELOCALIZING
        return MoveResult(True, "relocalizing")

    def tick(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")

        if self.state == RobotRuntimeState.MOVING and not self.paused:
            if self._target_waypoint == "ELEV_CAR" or (self.inside_lift and self._target_waypoint == "ELEV_WAIT"):
                self._check_crossing()
            self._move_remaining_s = max(0.0, self._move_remaining_s - seconds)
            if self._move_remaining_s == 0.0:
                self._complete_move()

        if self.state == RobotRuntimeState.RELOCALIZING:
            self._relocalize_remaining_s = max(0.0, self._relocalize_remaining_s - seconds)
            if self._relocalize_remaining_s == 0.0:
                self._complete_relocalization()

    def force_arrive(self) -> None:
        if self.state != RobotRuntimeState.MOVING:
            raise RobotRejected("robot is not moving")
        self._move_remaining_s = 0.0
        self._complete_move()

    def carry_to_level(self, level: int) -> None:
        if level < 1 or level > TOP_ROBOT_LEVEL:
            raise RobotRejected(f"level must be between 1 and {TOP_ROBOT_LEVEL}")
        if not self.inside_lift:
            raise RobotRejected("robot can be carried to another level only while inside a lift")
        self.physical_level = level
        self.nearest_waypoint = "ELEV_CAR"
        self.inside_lift = True

    def mark_lift_doors_open(self, level: int) -> None:
        self.doors_open_level = level

    def mark_lift_doors_closed(self) -> None:
        self.doors_open_level = None

    def set_available(self) -> None:
        self._stop_dock_charging()
        self.state = RobotRuntimeState.IDLE
        self.fault_reason = None
        self.paused = False

    def set_busy(self) -> None:
        self._stop_dock_charging()
        self.state = RobotRuntimeState.HOLDING

    def set_battery(self, percent: int) -> None:
        self.battery_pct = validate_battery(percent)
        self._dock_charge_elapsed_us = 0
        self._charge_session_revision += 1

    def set_low_battery(self) -> None:
        self.set_battery(10)

    def set_blocked(self, reason: str) -> None:
        self._stop_dock_charging()
        self.state = RobotRuntimeState.BLOCKED
        self.fault_reason = reason
        self.paused = True

    def set_stuck(self, reason: str) -> None:
        self._stop_dock_charging()
        self.state = RobotRuntimeState.STUCK
        self.fault_reason = reason

    def set_offline(self, reason: str) -> None:
        self._stop_dock_charging()
        self.state = RobotRuntimeState.OFFLINE
        self.fault_reason = reason

    def set_lost(self, reason: str) -> None:
        self._stop_dock_charging()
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
        self._stop_dock_charging()
        self.current_job_id = job_id
        self.laden = laden

    def clear_job(self, *, unloaded: bool = True) -> None:
        self.current_job_id = None
        if unloaded:
            self.laden = False

    def clear_recovered_motion_intent(self) -> None:
        """Discard a stopped command only after operations verifies physical recovery."""
        if self.inside_lift or self.crossing_uncertain or self.occupied_lift_id:
            raise RobotRejected("lift occupancy must be reconciled before clearing motion")
        self._target_waypoint = None
        self._move_remaining_s = 0.0
        self._pending_map_level = None
        self._relocalize_remaining_s = 0.0

    def _ensure_can_move(self) -> None:
        self._ensure_not_terminal_fault()
        if self.state == RobotRuntimeState.BLOCKED:
            raise RobotBlocked(self.fault_reason or "robot is blocked")
        if self.state in (RobotRuntimeState.MOVING, RobotRuntimeState.RELOCALIZING, RobotRuntimeState.HOLDING):
            raise RobotBusy(f"{self.name} is {self.state.value}")

    def _ensure_not_terminal_fault(self) -> None:
        if self.state == RobotRuntimeState.OFFLINE:
            raise RobotOffline(self.fault_reason or "robot is offline")
        if self.state == RobotRuntimeState.LOST:
            raise RobotLost(self.fault_reason or "robot is lost")
        if self.state == RobotRuntimeState.STUCK:
            raise RobotRejected(self.fault_reason or "robot is stuck")

    def _complete_move(self) -> None:
        target = self._target_waypoint
        if target == "ELEV_CAR" or (self.inside_lift and target == "ELEV_WAIT"):
            self._check_crossing()
        self._target_waypoint = None
        if target is None:
            self.state = RobotRuntimeState.IDLE
            return
        self.nearest_waypoint = target
        if target == "ELEV_CAR":
            self.inside_lift = True
        elif target == "ELEV_WAIT" and self.inside_lift:
            self.inside_lift = False
        if target in {"ELEV_CAR", "ELEV_WAIT"}:
            self.crossing_uncertain = False
        self.battery_pct = max(0, self.battery_pct - 1)
        self.state = RobotRuntimeState.IDLE

    def _check_crossing(self) -> None:
        if self.crossing_guard:
            try:
                self.crossing_guard()
            except Exception:
                self.crossing_uncertain = self.crossing_uncertain or self.state == RobotRuntimeState.MOVING or self.inside_lift
                self.set_blocked("crossing authority lost; maintenance clearance required")
                raise

    def _complete_relocalization(self) -> None:
        target_level = self._pending_map_level
        self._pending_map_level = None
        if target_level != self.physical_level:
            self.state = RobotRuntimeState.LOST
            self.fault_reason = f"loaded map level {target_level} while physically on level {self.physical_level}"
            return
        if self.nearest_waypoint not in delivery_waypoints_for_level(target_level):
            self.state = RobotRuntimeState.LOST
            self.fault_reason = f"{self.nearest_waypoint} is not covered by level {target_level} map"
            return
        self.active_map_level = target_level
        self.state = RobotRuntimeState.IDLE


def delivery_waypoints_for_level(level: int) -> set[str]:
    points = guest_level_waypoints(level)
    if level == GROUND_ROBOT_LEVEL:
        return points & {"DOCK", "KITCHEN", "ELEV_WAIT", "ELEV_CAR"}
    return {point for point in points if point in {"ELEV_WAIT", "ELEV_CAR"} or point.startswith("ROOM_")}
