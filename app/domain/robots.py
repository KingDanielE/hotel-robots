"""Robot records and start-eligibility rules."""

from dataclasses import dataclass
from typing import Optional
import math

from app.domain.building import GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL
from app.domain.constants import (
    DELIVERY_CAPACITY_KG,
    DELIVERY_MIN_START_BATTERY,
    LOGISTICS_MIN_START_BATTERY,
    JobType,
    RobotKind,
    RobotState,
)


@dataclass
class Robot:
    id: str
    name: str
    kind: RobotKind
    state: RobotState = RobotState.AVAILABLE
    battery_pct: float = 100
    assignment_generation: int = 0
    current_level: int = 1
    active_map_level: Optional[int] = None
    nearest_waypoint: Optional[str] = None
    current_point: Optional[str] = None
    current_job_id: Optional[str] = None
    laden: bool = False
    selected_lift_id: Optional[str] = None
    occupied_lift_id: Optional[str] = None
    can_enter_guest_corridor: bool = False
    fills_lift_car: bool = False
    capacity_kg: Optional[int] = None

    def __post_init__(self) -> None:
        validate_battery(self.battery_pct)
        if (
            not isinstance(self.current_level, int)
            or isinstance(self.current_level, bool)
            or self.current_level < GROUND_ROBOT_LEVEL
            or self.current_level > TOP_ROBOT_LEVEL
        ):
            raise ValueError(
                f"current_level must be between {GROUND_ROBOT_LEVEL} and {TOP_ROBOT_LEVEL}"
            )
        if self.kind == RobotKind.DELIVERY:
            self.can_enter_guest_corridor = True
            self.fills_lift_car = False
            self.capacity_kg = DELIVERY_CAPACITY_KG
            if self.active_map_level is None:
                self.active_map_level = self.current_level
            if self.nearest_waypoint is None:
                self.nearest_waypoint = "DOCK" if self.current_level == 1 else "ELEV_WAIT"
        else:
            self.can_enter_guest_corridor = False
            self.fills_lift_car = True
            self.capacity_kg = None
            if self.current_point is None:
                self.current_point = "DOCK"

    @property
    def available_for_new_job(self) -> bool:
        if self.current_job_id is not None:
            return False
        if self.state == RobotState.AVAILABLE:
            return True
        return (self.kind == RobotKind.DELIVERY and self.state == RobotState.CHARGING
                and not self.laden and self.current_level == GROUND_ROBOT_LEVEL
                and self.active_map_level == GROUND_ROBOT_LEVEL
                and self.nearest_waypoint == "DOCK")

    @property
    def min_start_battery(self) -> int:
        if self.kind == RobotKind.DELIVERY:
            return DELIVERY_MIN_START_BATTERY
        return LOGISTICS_MIN_START_BATTERY

    def can_start(self, job_type: JobType) -> tuple[bool, Optional[str]]:
        if not self.available_for_new_job:
            return False, f"{self.name} is not available"

        if job_type != JobType.RETURN_TO_DOCK and self.battery_pct < self.min_start_battery:
            return False, f"{self.name} battery is {self.battery_pct}%, below {self.min_start_battery}% minimum"

        if job_type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and self.kind != RobotKind.DELIVERY:
            return False, f"{self.name} cannot reach guest room doors"

        if job_type == JobType.LOGISTICS_RUN and self.kind != RobotKind.LOGISTICS:
            return False, f"{self.name} is not the logistics robot"

        return True, None


def default_fleet() -> list[Robot]:
    return [
        Robot(id="delivery_1", name="Delivery 1", kind=RobotKind.DELIVERY),
        Robot(id="delivery_2", name="Delivery 2", kind=RobotKind.DELIVERY),
        Robot(id="logistics_1", name="Logistics", kind=RobotKind.LOGISTICS),
    ]


def validate_battery(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("battery_pct must be a finite number between 0 and 100")
    return value
