"""Building numbering conversions.

Three parties count the same building differently:
- lift controller floors: 0-6, where 0 is ground
- robot levels: 1-7, where 1 is ground
- guest room floors: 1-6, encoded in the first room digit
"""

GROUND_LIFT_FLOOR = 0
TOP_LIFT_FLOOR = 6
GROUND_ROBOT_LEVEL = 1
TOP_ROBOT_LEVEL = 7
GROUND_GUEST_FLOOR = 0
TOP_GUEST_FLOOR = 6
ROOMS_PER_GUEST_FLOOR = 20
MANUAL_DOOR_GUEST_FLOORS = {2}
MANUAL_DOOR_LIFT_FLOORS = {2}

DELIVERY_GROUND_WAYPOINTS = {"DOCK", "KITCHEN", "ELEV_WAIT", "ELEV_CAR"}
DELIVERY_GUEST_BASE_WAYPOINTS = {"ELEV_WAIT", "ELEV_CAR"}


class BuildingConversionError(ValueError):
    """Raised when a floor, level, or room conversion is outside the hotel."""


def _require_range(name: str, value: int, minimum: int, maximum: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise BuildingConversionError(f"{name} must be an integer; got {value!r}")
    if value < minimum or value > maximum:
        raise BuildingConversionError(f"{name} must be between {minimum} and {maximum}; got {value}")


def level_from_lift_floor(floor: int) -> int:
    _require_range("lift floor", floor, GROUND_LIFT_FLOOR, TOP_LIFT_FLOOR)
    return floor + 1


def lift_floor_from_level(level: int) -> int:
    _require_range("robot level", level, GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL)
    return level - 1


def robot_level_has_manual_door(level: int) -> bool:
    """Return whether a robot cannot verify the landing door at this level."""

    return lift_floor_from_level(level) in MANUAL_DOOR_LIFT_FLOORS


def logistics_point_available(point: str, level: int) -> bool:
    """Validate a service point against its physical robot level."""

    _require_range("robot level", level, GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL)
    point = point.upper().strip()
    if point == "LIFT":
        return True
    if level == GROUND_ROBOT_LEVEL:
        return point in {"DOCK", "STORE", "LAUNDRY"}
    return point == "SERVICE_ROOM"


def level_from_guest_floor(guest_floor: int) -> int:
    _require_range("guest floor", guest_floor, 1, TOP_GUEST_FLOOR)
    return guest_floor + 1


def lift_floor_from_guest_floor(guest_floor: int) -> int:
    _require_range("guest floor", guest_floor, 1, TOP_GUEST_FLOOR)
    return guest_floor


def guest_floor_from_level(level: int) -> int:
    _require_range("guest robot level", level, GROUND_ROBOT_LEVEL + 1, TOP_ROBOT_LEVEL)
    return level - 1


def guest_level_waypoints(level: int) -> set[str]:
    """Return valid delivery waypoints on a level."""

    _require_range("robot level", level, GROUND_ROBOT_LEVEL, TOP_ROBOT_LEVEL)
    if level == GROUND_ROBOT_LEVEL:
        return set(DELIVERY_GROUND_WAYPOINTS)

    guest_floor = guest_floor_from_level(level)
    room_points = {f"ROOM_{guest_floor}{room_index:02d}" for room_index in range(1, ROOMS_PER_GUEST_FLOOR + 1)}
    return set(DELIVERY_GUEST_BASE_WAYPOINTS) | room_points
