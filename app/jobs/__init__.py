"""Job mutation service used by staff and agent tools."""

from app.jobs.service import JobService, JobServiceError

__all__ = ["JobService", "JobServiceError"]
