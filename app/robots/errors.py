"""Robot simulator errors."""


class RobotError(RuntimeError):
    """Base robot simulator error."""


class RobotRejected(RobotError):
    """Raised when a robot rejects a command."""


class RobotOffline(RobotRejected):
    """Raised when a robot is offline."""


class RobotLost(RobotRejected):
    """Raised when a robot is lost."""


class RobotBlocked(RobotRejected):
    """Raised when a robot is blocked."""


class RobotBusy(RobotRejected):
    """Raised when a robot cannot accept another command."""


class InvalidWaypoint(RobotRejected):
    """Raised when a delivery waypoint is invalid for the active map."""


class InvalidPoint(RobotRejected):
    """Raised when a logistics point is invalid for the current level."""
