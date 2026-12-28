"""Robot simulators and orchestrator control adapters."""

from app.robots.adapters import DeliveryRobotAdapter, LogisticsRobotAdapter, RobotControlAdapter
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.errors import (
    InvalidPoint,
    InvalidWaypoint,
    RobotBlocked,
    RobotBusy,
    RobotError,
    RobotLost,
    RobotOffline,
    RobotRejected,
)
from app.robots.logistics import LogisticsRobotSimulator
from app.robots.models import MoveResult, RobotRuntimeState, RobotStatus
from app.robots.service import RobotService

__all__ = [
    "DeliveryRobotAdapter",
    "DeliveryRobotSimulator",
    "InvalidPoint",
    "InvalidWaypoint",
    "LogisticsRobotAdapter",
    "LogisticsRobotSimulator",
    "MoveResult",
    "RobotBlocked",
    "RobotBusy",
    "RobotControlAdapter",
    "RobotError",
    "RobotLost",
    "RobotOffline",
    "RobotRejected",
    "RobotRuntimeState",
    "RobotService",
    "RobotStatus",
]
