"""Audit records for actions taken from the operations console."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.domain.jobs import utc_now


def _jsonable(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


@dataclass
class OperationEvent:
    action: str
    target_type: str
    target_id: str
    arguments: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: f"operation_{uuid4().hex[:12]}")
    created_at: datetime = field(default_factory=utc_now)
    completed_at: Optional[datetime] = None
    status: str = "started"
    before: Optional[dict] = None
    after: Optional[dict] = None
    result: Optional[dict] = None
    error: Optional[str] = None

    def succeed(self, *, before: Optional[dict], after: Optional[dict], result: Optional[dict] = None) -> None:
        self.before = _jsonable(before)
        self.after = _jsonable(after)
        self.result = _jsonable(result or {})
        self.status = "succeeded"
        self.completed_at = utc_now()
        getattr(self, '_checkpoint', lambda: None)()

    def fail(self, error: str, *, before: Optional[dict] = None) -> None:
        self.before = _jsonable(before)
        self.error = error
        self.status = "failed"
        self.completed_at = utc_now()
        getattr(self, '_checkpoint', lambda: None)()

    def to_dict(self) -> dict:
        return {
            "kind": "operation",
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "status": self.status,
            "action": self.action,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "arguments": _jsonable(self.arguments),
            "before": _jsonable(self.before),
            "after": _jsonable(self.after),
            "result": _jsonable(self.result),
            "error": self.error,
        }


class OperationAuditLog:
    def __init__(self) -> None:
        self.events: list[OperationEvent] = []
        self._lock = threading.RLock()
        self.checkpoint = lambda: None

    def start(self, *, action: str, target_type: str, target_id: str, arguments: Optional[dict] = None) -> OperationEvent:
        event = OperationEvent(
            action=action,
            target_type=target_type,
            target_id=target_id,
            arguments=dict(arguments or {}),
        )
        with self._lock:
            self.events.append(event)
        event._checkpoint = self.checkpoint
        self.checkpoint()
        return event

    def get(self, event_id: str) -> OperationEvent:
        with self._lock:
            for event in self.events:
                if event.id == event_id:
                    return event
        raise KeyError(f"unknown operation event {event_id}")

    def list_events(self) -> list[dict]:
        with self._lock:
            return [event.to_dict() for event in self.events]
