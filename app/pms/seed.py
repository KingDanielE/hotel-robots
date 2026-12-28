"""Seed rooms and request feed for the mock PMS."""

from app.pms.models import PmsRequest, PmsRoom


def seed_rooms() -> list[PmsRoom]:
    vip_rooms = {"601"}
    named_guests = {
        "304": "T. Vasilakis",
        "601": "Mr Mor",
        "611": "A. Haddad",
        "105": "R. Chen",
        "218": "S. Okafor",
    }
    rooms = []
    for floor in range(1, 7):
        for index in range(1, 21):
            room = f"{floor}{index:02d}"
            rooms.append(
                PmsRoom(
                    room=room,
                    floor=floor,
                    occupied=True,
                    guest=named_guests.get(room, f"Guest {room}"),
                    vip=room in vip_rooms,
                )
            )
    return rooms


def seed_requests() -> list[PmsRequest]:
    return [
        PmsRequest(
            id="req_2001",
            t=0,
            room="304",
            text="2 bath towels",
            channel="housekeeping",
            priority_hint=None,
            created_at="2026-03-02T20:00:00Z",
        ),
        PmsRequest(
            id="req_2002",
            t=3,
            room="3??",
            text="Bottle of still water for the couple on three",
            channel="front_desk",
            priority_hint=None,
            created_at="2026-03-02T20:03:00Z",
        ),
        PmsRequest(
            id="req_2003",
            t=6,
            room="218",
            text="Toothbrush kit",
            channel="front_desk",
            priority_hint=None,
            created_at="2026-03-02T20:06:00Z",
        ),
        PmsRequest(
            id="req_2004",
            t=9,
            room="714",
            text="Extra pillow",
            channel="housekeeping",
            priority_hint=None,
            created_at="2026-03-02T20:09:00Z",
        ),
        PmsRequest(
            id="req_2005",
            t=12,
            room="601",
            text="The usual for Mr Mor",
            channel="front_desk",
            priority_hint=None,
            created_at="2026-03-02T20:12:00Z",
        ),
        PmsRequest(
            id="req_2006",
            t=14,
            room="611",
            text="Fresh linens",
            channel="housekeeping",
            priority_hint=None,
            created_at="2026-03-02T20:14:00Z",
        ),
        PmsRequest(
            id="req_2007",
            t=15,
            room="105",
            text="Ice bucket",
            channel="front_desk",
            priority_hint="urgent",
            created_at="2026-03-02T20:15:00Z",
        ),
        PmsRequest(
            id="req_2001",
            t=16,
            room="304",
            text="2 bath towels",
            channel="housekeeping",
            priority_hint=None,
            created_at="2026-03-02T20:16:00Z",
        ),
    ]
