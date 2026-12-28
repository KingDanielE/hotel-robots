"""Orchestrator-level errors."""


class LiftRideError(RuntimeError):
    """Raised when a lift ride cannot be completed safely."""


class LiftRideCancelled(LiftRideError):
    """Service work stopped; only already committed physical work may finish."""


class RobotRideFault(LiftRideError):
    """A robot fault observed by the ride supervisor."""

    def __init__(self, message: str, *, state) -> None:
        super().__init__(message)
        self.state = state
