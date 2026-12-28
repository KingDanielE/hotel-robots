import unittest

from app.domain.constants import JobState, Team
from app.domain.state import SystemState
from app.pms.client import PmsClient
from app.pms.errors import PmsServerError
from app.pms.mock_service import MockPmsService, PmsMockClock
from app.pms.poller import PmsPoller


class FailFirstStatusClient(PmsClient):
    def __init__(self, service):
        super().__init__(service)
        self.failed = False

    def post_status(self, request_id: str, status: str, note: str) -> dict:
        if not self.failed:
            self.failed = True
            raise PmsServerError("status endpoint temporarily unavailable")
        return super().post_status(request_id, status, note)


class PmsStatusOutboxTests(unittest.TestCase):
    def test_failed_accepted_is_superseded_by_completion(self):
        service = MockPmsService(failure_rate=0, timeout_rate=0)
        state = SystemState()
        poller = PmsPoller(FailFirstStatusClient(service), state)
        poller.poll_once()
        job = next(iter(state.jobs.values()))
        state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason='manual delivery')
        job.transition_to(JobState.DONE)
        poller.report_job_update(job.id)
        poller.poll_once()
        self.assertEqual([u.status for u in service.status_updates_for('req_2001')], ['completed'])

    def test_failed_status_callback_is_retried_after_cursor_advances(self):
        service = MockPmsService(clock=PmsMockClock(now_minutes=0))
        state = SystemState()
        poller = PmsPoller(FailFirstStatusClient(service), state)

        first = poller.poll_once()
        self.assertEqual(poller.cursor, "c_1")
        self.assertEqual(first.pending_statuses, 1)
        self.assertEqual(service.status_updates, [])

        second = poller.poll_once()
        self.assertEqual(second.pending_statuses, 0)
        self.assertEqual(service.status_updates_for("req_2001")[0].status, "accepted")
        self.assertEqual(len(state.jobs), 1)

    def test_later_human_escalation_and_completion_are_reported(self):
        service = MockPmsService(clock=PmsMockClock(now_minutes=0))
        state = SystemState()
        poller = PmsPoller(PmsClient(service), state)
        poller.poll_once()
        job = next(iter(state.jobs.values()))

        state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING, reason="robot stuck")
        escalation = poller.report_job_update(job.id)
        self.assertEqual(escalation.statuses_posted, 1)
        self.assertIn("escalated to housekeeping", service.status_updates[-1].note)

        state.handoffs[next(iter(state.handoffs))].resolve()
        job.transition_to(JobState.DONE)
        completion = poller.report_job_update(job.id)
        self.assertEqual(completion.statuses_posted, 1)
        self.assertEqual(service.status_updates[-1].status, "completed")


if __name__ == "__main__":
    unittest.main()
