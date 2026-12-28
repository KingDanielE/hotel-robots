"""Shared domain constants and enums."""

from enum import Enum


class StrEnum(str, Enum):
    """Small Python 3.9-compatible string enum."""

    def __str__(self) -> str:
        return self.value


class JobType(StrEnum):
    PMS_DELIVERY = "pms_delivery"
    # Backwards-compatible name for early phase code. PMS_DELIVERY is the
    # canonical type; CHAT_DELIVERY is intentionally separate.
    GUEST_DELIVERY = "pms_delivery"
    CHAT_DELIVERY = "chat_delivery"
    LOGISTICS_RUN = "logistics_run"
    RETURN_TO_DOCK = "return_to_dock"
    CANCELLATION_RECOVERY = "cancellation_recovery"


class JobState(StrEnum):
    NEW = "new"
    QUEUED = "queued"
    ASSIGNED = "assigned"
    AT_DOOR = "at_door"
    DONE = "done"
    WITH_HUMAN = "with_human"
    FAILED = "failed"


class JobSource(StrEnum):
    PMS = "pms"
    CHAT = "chat"


class Priority(StrEnum):
    NORMAL = "normal"
    URGENT = "urgent"


class RobotKind(StrEnum):
    DELIVERY = "delivery"
    LOGISTICS = "logistics"


class RobotState(StrEnum):
    AVAILABLE = "available"
    BUSY = "busy"
    MOVING = "moving"
    CHARGING = "charging"
    STUCK = "stuck"
    OFFLINE = "offline"
    LOST = "lost"
    BLOCKED = "blocked"


class Team(StrEnum):
    FRONT_DESK = "front_desk"
    HOUSEKEEPING = "housekeeping"
    MAINTENANCE = "maintenance"


class HandoffStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class LiftReservationState(StrEnum):
    RESERVED = "reserved"
    BOARDING = "boarding"
    RIDING = "riding"
    ALIGHTING = "alighting"
    RELEASING = "releasing"
    RELEASED = "released"


DELIVERY_MIN_START_BATTERY = 20
# Simulator policy: one percentage point per eligible dock minute.
DELIVERY_CHARGE_INTERVAL_US = 60_000_000
LOGISTICS_MIN_START_BATTERY = 35
DELIVERY_CAPACITY_KG = 5
