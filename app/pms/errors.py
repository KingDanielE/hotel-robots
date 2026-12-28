"""PMS client and mock-service errors."""


class PmsError(RuntimeError):
    """Base PMS integration error."""


class PmsServerError(PmsError):
    """Raised when the mock PMS simulates a 500 response."""


class PmsTimeout(PmsError):
    """Raised when the mock PMS simulates a timeout."""


class PmsBadRequest(PmsError):
    """Raised when a request payload is invalid."""


class PmsNotFound(PmsError):
    """Raised when a PMS resource is not found."""
