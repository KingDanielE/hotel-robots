"""Core domain model for Hotel Robot Operator."""

from app.domain.building import (
    GROUND_LIFT_FLOOR,
    GROUND_ROBOT_LEVEL,
    TOP_GUEST_FLOOR,
    TOP_LIFT_FLOOR,
    TOP_ROBOT_LEVEL,
    guest_floor_from_level,
    level_from_lift_floor,
    lift_floor_from_level,
)
from app.domain.constants import (
    HandoffStatus,
    LiftReservationState,
    JobSource,
    JobState,
    JobType,
    Priority,
    RobotKind,
    RobotState,
    Team,
)
from app.domain.handoffs import Handoff
from app.domain.hard_rules import RuleDecision, decide_guest_delivery, decide_logistics_run
from app.domain.jobs import Job, JobEvent, InvalidJobTransition
from app.domain.lifts import InvalidLiftReservationTransition, LiftReservation
from app.domain.robots import Robot, default_fleet
from app.domain.rooms import Room, RoomValidationError, parse_room
from app.domain.state import SystemState

__all__ = [
    "GROUND_LIFT_FLOOR",
    "GROUND_ROBOT_LEVEL",
    "TOP_GUEST_FLOOR",
    "TOP_LIFT_FLOOR",
    "TOP_ROBOT_LEVEL",
    "Job",
    "JobEvent",
    "JobSource",
    "JobState",
    "JobType",
    "Handoff",
    "HandoffStatus",
    "InvalidJobTransition",
    "LiftReservation",
    "InvalidLiftReservationTransition",
    "LiftReservationState",
    "Priority",
    "RuleDecision",
    "Robot",
    "RobotKind",
    "RobotState",
    "Room",
    "RoomValidationError",
    "SystemState",
    "Team",
    "decide_guest_delivery",
    "decide_logistics_run",
    "default_fleet",
    "guest_floor_from_level",
    "level_from_lift_floor",
    "lift_floor_from_level",
    "parse_room",
]
