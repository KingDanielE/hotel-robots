"""Shared robot simulator models."""

from dataclasses import dataclass, field
from typing import Optional

from app.domain.constants import RobotKind, StrEnum


class RobotRuntimeState(StrEnum):
    IDLE = "idle"
    MOVING = "moving"
    BLOCKED = "blocked"
    CHARGING = "charging"
    RELOCALIZING = "relocalizing"
    LOST = "lost"
    OFFLINE = "offline"
    STUCK = "stuck"
    HOLDING = "holding"


@dataclass(frozen=True)
class MoveResult:
    accepted: bool
    reason: str = ""


@dataclass(frozen=True)
class RobotStatus:
    robot_id: str
    name: str
    kind: RobotKind
    state: RobotRuntimeState
    battery_pct: int
    level: int
    active_map_level: Optional[int] = None
    nearest_waypoint: Optional[str] = None
    point: Optional[str] = None
    busy: bool = False
    laden: bool = False
    inside_lift: bool = False
    current_job_id: Optional[str] = None
    fault_reason: Optional[str] = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "robot_id": self.robot_id,
            "name": self.name,
            "kind": self.kind.value,
            "state": self.state.value,
            "battery_pct": self.battery_pct,
            "level": self.level,
            "active_map_level": self.active_map_level,
            "nearest_waypoint": self.nearest_waypoint,
            "point": self.point,
            "busy": self.busy,
            "laden": self.laden,
            "inside_lift": self.inside_lift,
            "current_job_id": self.current_job_id,
            "fault_reason": self.fault_reason,
            "extra": dict(self.extra),
        }
