"""Validation helpers used before dispatching jobs."""

from dataclasses import dataclass
from typing import Optional
import math
import re

from app.domain.constants import DELIVERY_CAPACITY_KG, JobSource, JobType, Priority, Team
from app.domain.jobs import Job
from app.domain.rooms import RoomValidationError, parse_room

UNSUPPORTED_DELIVERY_TERMS = {
    "alcohol": "robots cannot deliver alcohol or items needing an ID check",
    "champagne": "robots cannot deliver alcohol or items needing an ID check",
    "beer": "robots cannot deliver alcohol or items needing an ID check",
    "wine": "robots cannot deliver alcohol or items needing an ID check",
    "liquor": "robots cannot deliver alcohol or items needing an ID check",
    "spirits": "robots cannot deliver alcohol or items needing an ID check",
    "ice bucket": "robots cannot carry open or spillable items",
    "hot meal": "robots cannot carry hot or open food",
    "cooked meal": "robots cannot carry hot or open food",
    "hot food": "robots cannot carry hot or open food",
    "hot drink": "robots cannot carry hot or open food",
    "open container": "robots cannot carry open or spillable items",
    "room key": "robots cannot deliver keys or items needing identity checks",
    "signed-for package": "robots cannot deliver items needing a signature",
    "signed for package": "robots cannot deliver items needing a signature",
    "signature required": "robots cannot deliver items needing a signature",
    "id check": "robots cannot deliver items needing an ID check",
}


@dataclass(frozen=True)
class DispatchDecision:
    accepted: bool
    action: str
    reason: str
    job: Optional[Job] = None
    team: Optional[Team] = None
    pms_status: Optional[str] = None


def unsupported_delivery_reason(
    item_text: str,
    *,
    weight_kg: Optional[float] = None,
    is_hot: bool = False,
    is_open: bool = False,
    contains_alcohol: bool = False,
    requires_signature: bool = False,
    requires_id_check: bool = False,
) -> Optional[str]:
    if weight_kg is not None:
        if isinstance(weight_kg, bool) or not isinstance(weight_kg, (int, float)) or not math.isfinite(weight_kg) or weight_kg < 0:
            return "item weight must be a non-negative number"
        if weight_kg > DELIVERY_CAPACITY_KG:
            return f"delivery robots can carry at most {DELIVERY_CAPACITY_KG} kg"
    if is_hot:
        return "robots cannot carry hot items"
    if is_open:
        return "robots can carry only sealed items"
    if contains_alcohol:
        return "robots cannot deliver alcohol or items needing an ID check"
    if requires_signature:
        return "robots cannot deliver items needing a signature"
    if requires_id_check:
        return "robots cannot deliver items needing an ID check"

    lower_text = item_text.lower()
    for term, reason in UNSUPPORTED_DELIVERY_TERMS.items():
        if term in lower_text:
            return reason
    if re.search(r'\b(vodka|whisk[ey]+|rum|gin|tequila|cocktail|unsealed|boiling|steaming)\b', lower_text):
        return 'this load is outside the sealed, non-hot, non-alcoholic delivery capability; front desk can follow up'
    weights = re.findall(r'(\d+(?:\.\d+)?)\s*(?:kg|kilograms?)\b', lower_text)
    if any(float(w) > DELIVERY_CAPACITY_KG for w in weights):
        return f'delivery robots can carry at most {DELIVERY_CAPACITY_KG} kg'
    return delivery_clarification(item_text)


def delivery_clarification(item_text: str) -> Optional[str]:
    """Conservative hotel stock list. Unknown or mixed loads require staff detail.

    Quantities are deliberately small: these are bin-sized stock packs, not bulk
    linen. The stock packing convention is documented in the README.
    """
    text = item_text.lower().strip(' .,!')
    quantities = {'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5', 'six': '6'}
    for word, digit in quantities.items():
        text = re.sub(r'\b' + word + r'\b', digit, text)
    text = re.sub(r'\b(?:sealed|extra|fresh|clean|please|a|an)\b', '', text)
    text = ' '.join(text.split())
    match = re.fullmatch(r'(?:(\d+)\s+)?(bath towels?|towels?|toothbrush(?: kit)?s?|toiletr(?:y|ies)(?: kit)?|bottled water|water|bottles? of (?:still )?water|chargers?|pillows?|linens?)', text)
    if not match:
        return 'Which standard item and quantity should we deliver? Unknown or mixed loads need front-desk confirmation.'
    count = int(match.group(1) or 1)
    item = match.group(2)
    limit = 1 if ('pillow' in item or 'linen' in item) else (4 if 'water' in item else 2)
    if count < 1 or count > limit:
        return f'This bin holds at most {limit} of that stock pack; front desk can arrange a bulk delivery.'
    return None


def validate_guest_delivery_request(
    *,
    room_text: Optional[str],
    item_text: str,
    source: JobSource,
    priority: Priority = Priority.NORMAL,
    pms_request_id: Optional[str] = None,
    weight_kg: Optional[float] = None,
    is_hot: bool = False,
    is_open: bool = False,
    contains_alcohol: bool = False,
    requires_signature: bool = False,
    requires_id_check: bool = False,
) -> DispatchDecision:
    if not room_text:
        return DispatchDecision(
            accepted=False,
            action="ask_front_desk",
            reason="missing room; ask one short question before creating a job",
            team=Team.FRONT_DESK,
        )

    try:
        room = parse_room(room_text)
    except RoomValidationError as exc:
        return DispatchDecision(
            accepted=False,
            action="ask_front_desk",
            reason=str(exc),
            team=Team.FRONT_DESK,
        )

    if not item_text or not item_text.strip():
        return DispatchDecision(
            accepted=False,
            action="ask_front_desk",
            reason="missing item; ask one short question before creating a job",
            team=Team.FRONT_DESK,
        )

    unsupported_reason = unsupported_delivery_reason(
        item_text,
        weight_kg=weight_kg,
        is_hot=is_hot,
        is_open=is_open,
        contains_alcohol=contains_alcohol,
        requires_signature=requires_signature,
        requires_id_check=requires_id_check,
    )
    if unsupported_reason:
        return DispatchDecision(
            accepted=False,
            action="front_desk_follow_up",
            reason=unsupported_reason,
            team=Team.FRONT_DESK,
            pms_status="rejected" if source == JobSource.PMS else None,
        )

    if not room.robot_reachable:
        job = Job.guest_delivery(
            room=room.room,
            item_text=item_text,
            source=source,
            pms_request_id=pms_request_id,
            priority=priority,
        )
        job.handoff_to(Team.HOUSEKEEPING, room.unreachable_reason or "room is not robot reachable")
        return DispatchDecision(
            accepted=True,
            action="handoff",
            reason=job.failure_reason or "room is not robot reachable",
            job=job,
            team=Team.HOUSEKEEPING,
            pms_status="accepted" if source == JobSource.PMS else None,
        )

    job = Job.guest_delivery(
        room=room.room,
        item_text=item_text,
        source=source,
        pms_request_id=pms_request_id,
        priority=priority,
    )
    return DispatchDecision(accepted=True, action="create_job", reason="guest delivery is valid", job=job)


def create_logistics_job(
    *,
    origin_point: str,
    destination_point: str,
    target_level: int,
    load_description: str,
    priority: Priority = Priority.NORMAL,
) -> Job:
    return Job.logistics_run(
        origin_point=origin_point,
        destination_point=destination_point,
        target_level=target_level,
        load_description=load_description,
        priority=priority,
    )
