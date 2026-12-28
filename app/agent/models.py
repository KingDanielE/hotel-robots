"""Models for agent turns, tool calls, and responses."""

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
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    return value


@dataclass(frozen=True)
class PlannedToolCall:
    name: str
    arguments: dict = field(default_factory=dict)
    call_id: Optional[str] = None


@dataclass
class AgentToolCall:
    name: str
    arguments: dict
    id: str = field(default_factory=lambda: f"tool_{uuid4().hex[:12]}")
    started_at: datetime = field(default_factory=utc_now)
    finished_at: Optional[datetime] = None
    result: Optional[dict] = None
    error: Optional[str] = None
    provider_call_id: Optional[str] = None

    def finish(self, result: dict) -> None:
        self.result = _jsonable(result)
        self.finished_at = utc_now()

    def fail(self, error: str) -> None:
        self.error = error
        self.finished_at = utc_now()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "arguments": _jsonable(self.arguments),
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "result": _jsonable(self.result),
            "error": self.error,
            "provider_call_id": self.provider_call_id,
        }


@dataclass
class AgentTurn:
    user_message: str
    conversation_id: str = "default"
    id: str = field(default_factory=lambda: f"turn_{uuid4().hex[:12]}")
    created_at: datetime = field(default_factory=utc_now)
    assistant_message: str = ""
    tool_calls: list[AgentToolCall] = field(default_factory=list)
    state_changes: list[dict] = field(default_factory=list)
    model: Optional[str] = None
    provider: Optional[str] = None
    provider_message: Optional[str] = None
    summary: Optional[str] = None
    status: Optional[str] = None
    details: list[dict] = field(default_factory=list)
    observed_at: Optional[str] = None

    def start_tool_call(self, name: str, arguments: dict) -> AgentToolCall:
        call = AgentToolCall(name=name, arguments=dict(arguments))
        self.tool_calls.append(call)
        return call

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "user_message": self.user_message,
            "conversation_id": self.conversation_id,
            "assistant_message": self.assistant_message,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "state_changes": _jsonable(self.state_changes),
            "model": self.model,
            "provider": self.provider,
            "provider_message": self.provider_message,
            "summary": self.summary,
            "status": self.status,
            "details": _jsonable(self.details),
            "observed_at": self.observed_at,
        }


@dataclass(frozen=True)
class AgentResponse:
    reply: str
    turn_id: str
    tool_calls: list[dict]
    state_changes: list[dict]
    conversation_id: str = "default"
    summary: Optional[str] = None
    status: Optional[str] = None
    details: list[dict] = field(default_factory=list)
    observed_at: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "reply": self.reply,
            "turn_id": self.turn_id,
            "tool_calls": _jsonable(self.tool_calls),
            "state_changes": _jsonable(self.state_changes),
            "conversation_id": self.conversation_id,
            "summary": self.summary,
            "status": self.status,
            "details": _jsonable(self.details),
            "observed_at": self.observed_at,
        }
