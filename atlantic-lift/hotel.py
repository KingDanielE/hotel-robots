"""Hotel Atlantic layout, and the two numbering worlds that have to be reconciled.

The VertiCore controller counts floors 0-6 (0 = ground). The Porter P1 counts
levels 1-7 (1 = ground). Rooms are numbered <guest-floor><room>, e.g. 304 is
room 4 on guest floor 3.
"""

GROUND_FLOOR = 0
TOP_FLOOR = 6
FLOORS = range(GROUND_FLOOR, TOP_FLOOR + 1)

# The floor-2 landing has a hand-operated swing door. The controller serves the
# floor normally and reports nothing unusual; a robot simply cannot get through.
MANUAL_DOOR_FLOORS = {2}

ROOMS_PER_FLOOR = 20


def level_of_floor(floor: int) -> int:
    """Controller floor -> robot level. The whole exam turns on this line."""
    return floor + 1


def floor_of_level(level: int) -> int:
    return level - 1


def parse_room(room: str):
    """Return (floor, level) for a room number, or raise ValueError."""
    room = str(room).strip()
    if not room.isdigit() or len(room) != 3:
        raise ValueError(f"room {room!r} is not a three-digit room number")
    floor = int(room[0])
    index = int(room[1:])
    if floor < 1 or floor > TOP_FLOOR:
        raise ValueError(f"room {room} would be on floor {floor}; the hotel has guest floors 1-6")
    if index < 1 or index > ROOMS_PER_FLOOR:
        raise ValueError(f"room {room} does not exist; floor {floor} has rooms {floor}01-{floor}{ROOMS_PER_FLOOR}")
    return floor, level_of_floor(floor)


def room_waypoint(room: str) -> str:
    return f"ROOM_{room}"


def waypoints_for_level(level: int):
    """Every waypoint on one level's map."""
    points = {"ELEV_WAIT", "ELEV_CAR"}
    if level == 1:
        points |= {"DOCK", "KITCHEN"}
    else:
        floor = floor_of_level(level)
        points |= {f"ROOM_{floor}{i:02d}" for i in range(1, ROOMS_PER_FLOOR + 1)}
    return points
