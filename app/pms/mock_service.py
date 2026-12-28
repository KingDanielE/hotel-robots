"""In-process mock PMS service."""

import random
from dataclasses import dataclass
from typing import Optional

from app.pms.errors import PmsBadRequest, PmsNotFound, PmsServerError, PmsTimeout
from app.pms.models import PmsRequest, PmsRequestPage, PmsRoom, PmsStatusUpdate
from app.pms.seed import seed_requests, seed_rooms

VALID_PMS_STATUSES = {"accepted", "completed", "rejected"}


@dataclass
class PmsMockClock:
    now_minutes: int = 0

    def advance(self, minutes: int) -> None:
        if minutes < 0:
            raise ValueError("minutes must be non-negative")
        self.now_minutes += minutes

    def reset(self) -> None:
        self.now_minutes = 0


class MockPmsService:
    """Partner PMS mock with cursor paging, simulated time, and failures."""

    def __init__(
        self,
        *,
        clock: Optional[PmsMockClock] = None,
        rooms: Optional[list[PmsRoom]] = None,
        requests: Optional[list[PmsRequest]] = None,
        failure_rate: float = 0.0,
        timeout_rate: float = 0.0,
        seed: int = 7,
    ) -> None:
        self.clock = clock or PmsMockClock()
        self.rooms = rooms if rooms is not None else seed_rooms()
        self.requests = requests if requests is not None else seed_requests()
        if failure_rate < 0 or timeout_rate < 0 or failure_rate + timeout_rate > 1:
            raise ValueError("failure and timeout rates must be non-negative and total at most 1")
        self.failure_rate = failure_rate
        self.timeout_rate = timeout_rate
        self.rng = random.Random(seed)
        self.status_updates: list[PmsStatusUpdate] = []
        self.force_next_error: Optional[str] = None

    def get_rooms(self) -> dict:
        self._maybe_fail()
        return {"rooms": [room.to_dict() for room in self.rooms]}

    def get_requests(self, since: Optional[str] = None, limit: int = 50) -> dict:
        self._maybe_fail()
        if limit < 1:
            raise PmsBadRequest("limit must be positive")

        start_index = self._parse_cursor(since)
        available_indices = [
            index
            for index, request in enumerate(self.requests)
            if index >= start_index and request.t <= self.clock.now_minutes
        ]

        page_indices = available_indices[:limit]
        items = [self.requests[index] for index in page_indices]
        if page_indices:
            next_index = page_indices[-1] + 1
        else:
            next_index = start_index

        has_more = any(
            index >= next_index and request.t <= self.clock.now_minutes
            for index, request in enumerate(self.requests)
        )
        page = PmsRequestPage(items=items, next_cursor=self._cursor(next_index), has_more=has_more)
        return page.to_dict()

    def post_status(self, request_id: str, status: str, note: str) -> dict:
        self._maybe_fail()
        if request_id not in {request.id for request in self.requests}:
            raise PmsNotFound(f"unknown PMS request {request_id}")
        if status not in VALID_PMS_STATUSES:
            raise PmsBadRequest(f"status must be one of {sorted(VALID_PMS_STATUSES)}")
        if not note:
            raise PmsBadRequest("note is required")

        update = PmsStatusUpdate(request_id=request_id, status=status, note=note)
        self.status_updates.append(update)
        return update.to_dict()

    def status_updates_for(self, request_id: str) -> list[PmsStatusUpdate]:
        return [update for update in self.status_updates if update.request_id == request_id]

    def fail_next(self, error_kind: str = "server") -> None:
        if error_kind not in {"server", "timeout"}:
            raise ValueError("error_kind must be 'server' or 'timeout'")
        self.force_next_error = error_kind

    def _maybe_fail(self) -> None:
        if self.force_next_error:
            error_kind = self.force_next_error
            self.force_next_error = None
            if error_kind == "timeout":
                raise PmsTimeout("mock PMS timeout")
            raise PmsServerError("mock PMS 500")

        roll = self.rng.random()
        if roll < self.timeout_rate:
            raise PmsTimeout("mock PMS timeout")
        if roll < self.timeout_rate + self.failure_rate:
            raise PmsServerError("mock PMS 500")

    @staticmethod
    def _cursor(index: int) -> str:
        return f"c_{index}"

    @staticmethod
    def _parse_cursor(cursor: Optional[str]) -> int:
        if cursor in (None, "", "start"):
            return 0
        if not cursor.startswith("c_"):
            raise PmsBadRequest("cursor must be opaque value returned by the PMS")
        try:
            value = int(cursor[2:])
        except ValueError as exc:
            raise PmsBadRequest("cursor must be opaque value returned by the PMS") from exc
        if value < 0:
            raise PmsBadRequest("cursor must be opaque value returned by the PMS")
        return value
