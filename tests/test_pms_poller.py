import unittest

from app.domain.constants import JobState, Team
from app.domain.state import SystemState
from app.pms.client import PmsClient
from app.pms.mock_service import MockPmsService, PmsMockClock
from app.pms.poller import PmsPoller


class PmsPollerTests(unittest.TestCase):
    def make_poller(self, now_minutes=0, limit=50):
        clock = PmsMockClock(now_minutes=now_minutes)
        service = MockPmsService(clock=clock)
        state = SystemState()
        poller = PmsPoller(PmsClient(service), state, limit=limit)
        return poller, state, service, clock

    def test_first_poll_at_t0_ingests_req_2001(self):
        poller, state, service, _clock = self.make_poller(now_minutes=0)

        report = poller.poll_once()

        self.assertEqual(report.fetched, 1)
        self.assertEqual(report.processed, 1)
        self.assertEqual(report.statuses_posted, 1)
        self.assertEqual(poller.cursor, "c_1")
        self.assertEqual(len(state.jobs), 1)
        job = next(iter(state.jobs.values()))
        self.assertEqual(job.pms_request_id, "req_2001")
        self.assertEqual(job.state, JobState.ASSIGNED)
        self.assertEqual(service.status_updates_for("req_2001")[0].status, "accepted")

    def test_poll_until_caught_up_processes_seed_feed_and_dedupes(self):
        poller, state, service, _clock = self.make_poller(now_minutes=20, limit=2)

        report = poller.poll_until_caught_up()

        self.assertEqual(report.fetched, 8)
        self.assertEqual(report.processed, 7)
        self.assertEqual(report.duplicates, 1)
        self.assertEqual(report.statuses_posted, 7)
        self.assertEqual(len(state.jobs), 3)
        self.assertEqual(poller.cursor, "c_8")
        self.assertEqual(len(service.status_updates), 7)
        self.assertEqual(state.validate_invariants(), [])

    def test_invalid_room_posts_rejected_and_creates_no_job(self):
        poller, state, service, clock = self.make_poller(now_minutes=0)
        poller.poll_once()
        clock.advance(3)

        report = poller.poll_once()

        self.assertEqual(report.fetched, 1)
        self.assertEqual(report.processed, 1)
        self.assertEqual(len(state.jobs), 1)
        updates = service.status_updates_for("req_2002")
        self.assertEqual(updates[0].status, "rejected")
        self.assertIn("three-digit room", updates[0].note)
        self.assertTrue(state.has_pms_request("req_2002"))

    def test_manual_door_room_posts_accepted_and_creates_housekeeping_handoff(self):
        poller, state, service, clock = self.make_poller(now_minutes=0)
        poller.poll_once()
        clock.advance(3)
        poller.poll_once()
        clock.advance(3)

        report = poller.poll_once()

        self.assertEqual(report.fetched, 1)
        job = [job for job in state.jobs.values() if job.pms_request_id == "req_2003"][0]
        self.assertEqual(job.state, JobState.WITH_HUMAN)
        self.assertEqual(job.assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(service.status_updates_for("req_2003")[0].status, "accepted")

    def test_nonexistent_room_posts_rejected_and_creates_no_job(self):
        poller, state, service, clock = self.make_poller(now_minutes=9)

        report = poller.poll_until_caught_up()

        self.assertEqual(report.fetched, 4)
        self.assertEqual(len([job for job in state.jobs.values() if job.pms_request_id == "req_2004"]), 0)
        updates = service.status_updates_for("req_2004")
        self.assertEqual(updates[0].status, "rejected")
        self.assertIn("guest floors", updates[0].note)

    def test_ambiguous_usual_request_posts_rejected_and_creates_no_job(self):
        poller, state, service, _clock = self.make_poller(now_minutes=12)

        poller.poll_until_caught_up()

        self.assertEqual(len([job for job in state.jobs.values() if job.pms_request_id == "req_2005"]), 0)
        updates = service.status_updates_for("req_2005")
        self.assertEqual(updates[0].status, "rejected")
        self.assertIn("usual", updates[0].note)

    def test_unsupported_urgent_ice_bucket_posts_rejected(self):
        poller, state, service, _clock = self.make_poller(now_minutes=15)

        poller.poll_until_caught_up()

        self.assertEqual(len([job for job in state.jobs.values() if job.pms_request_id == "req_2007"]), 0)
        updates = service.status_updates_for("req_2007")
        self.assertEqual(updates[0].status, "rejected")
        self.assertIn("spillable", updates[0].note)

    def test_pms_failure_leaves_cursor_unchanged(self):
        poller, state, service, _clock = self.make_poller(now_minutes=20)
        service.fail_next("server")

        report = poller.poll_once()

        self.assertEqual(report.errors, ["mock PMS 500"])
        self.assertIsNone(poller.cursor)
        self.assertEqual(report.cursor_before, report.cursor_after)
        self.assertEqual(state.jobs, {})

    def test_has_more_loop_processes_multiple_pages(self):
        poller, _state, _service, _clock = self.make_poller(now_minutes=20, limit=1)

        report = poller.poll_until_caught_up()

        self.assertEqual(report.fetched, 8)
        self.assertEqual(report.duplicates, 1)
        self.assertEqual(poller.cursor, "c_8")
        self.assertFalse(report.has_more)

    def test_status_failure_is_reported(self):
        poller, state, service, _clock = self.make_poller(now_minutes=0)
        service.fail_next("server")

        report = poller.poll_once()

        self.assertEqual(report.errors, ["mock PMS 500"])
        self.assertEqual(state.jobs, {})
        self.assertIsNone(poller.cursor)


if __name__ == "__main__":
    unittest.main()
