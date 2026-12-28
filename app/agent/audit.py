"""In-memory audit trail for every staff chat turn."""

import threading

from app.agent.models import AgentTurn


class AgentAuditLog:
    def __init__(self) -> None:
        self.turns: list[AgentTurn] = []
        self._lock = threading.RLock()

    def start_turn(self, user_message: str, conversation_id: str = "default") -> AgentTurn:
        return AgentTurn(user_message=user_message, conversation_id=conversation_id)

    def record_turn(self, turn: AgentTurn) -> None:
        with self._lock:
            self.turns.append(turn)

    def get_turn(self, turn_id: str) -> AgentTurn:
        with self._lock:
            for turn in self.turns:
                if turn.id == turn_id:
                    return turn
        raise KeyError(f"unknown agent turn {turn_id}")

    def list_turns(self) -> list[dict]:
        with self._lock:
            return [turn.to_dict() for turn in self.turns]
