"""Room parsing, validation, and reachability."""

from dataclasses import dataclass
from typing import Optional

from app.domain.building import (
    MANUAL_DOOR_GUEST_FLOORS,
    ROOMS_PER_GUEST_FLOOR,
    TOP_GUEST_FLOOR,
    level_from_guest_floor,
    lift_floor_from_guest_floor,
)


class RoomValidationError(ValueError):
    """Raised when a room string does not represent a valid Hotel Atlantic room."""


@dataclass(frozen=True)
class Room:
    room: str
    guest_floor: int
    lift_floor: int
    robot_level: int
    waypoint: str

    @property
    def robot_reachable(self) -> bool:
        return self.guest_floor not in MANUAL_DOOR_GUEST_FLOORS

    @property
    def unreachable_reason(self) -> Optional[str]:
        if self.robot_reachable:
            return None
        return (
            f"room {self.room} is on floor {self.guest_floor}, "
            "where the landing has a manual swing door"
        )


def parse_room(room_text: str) -> Room:
    room = str(room_text).strip()
    if not room.isdigit() or len(room) != 3:
        raise RoomValidationError(f"room {room!r} is not a three-digit room number")

    guest_floor = int(room[0])
    room_index = int(room[1:])

    if guest_floor < 1 or guest_floor > TOP_GUEST_FLOOR:
        raise RoomValidationError(
            f"room {room} would be on floor {guest_floor}; the hotel has guest floors 1-{TOP_GUEST_FLOOR}"
        )

    if room_index < 1 or room_index > ROOMS_PER_GUEST_FLOOR:
        raise RoomValidationError(
            f"room {room} does not exist; floor {guest_floor} has rooms "
            f"{guest_floor}01-{guest_floor}{ROOMS_PER_GUEST_FLOOR}"
        )

    return Room(
        room=room,
        guest_floor=guest_floor,
        lift_floor=lift_floor_from_guest_floor(guest_floor),
        robot_level=level_from_guest_floor(guest_floor),
        waypoint=f"ROOM_{room}",
    )


def is_room_valid(room_text: str) -> bool:
    try:
        parse_room(room_text)
    except RoomValidationError:
        return False
    return True


def is_room_robot_reachable(room_text: str) -> bool:
    return parse_room(room_text).robot_reachable
