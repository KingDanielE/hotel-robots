import unittest

from app.pms.errors import PmsBadRequest, PmsServerError, PmsTimeout
from app.pms.mock_service import MockPmsService, PmsMockClock


class MockPmsServiceTests(unittest.TestCase):
    def test_rooms_endpoint_returns_120_rooms(self):
        service = MockPmsService()

        response = service.get_rooms()

        self.assertEqual(len(response["rooms"]), 120)
        self.assertEqual(response["rooms"][0]["room"], "101")
        self.assertEqual(response["rooms"][-1]["room"], "620")

    def test_request_feed_returns_only_arrived_requests(self):
        clock = PmsMockClock(now_minutes=0)
        service = MockPmsService(clock=clock)

        at_zero = service.get_requests(since=None, limit=10)
        clock.advance(3)
        at_three = service.get_requests(since=at_zero["next_cursor"], limit=10)

        self.assertEqual([item["id"] for item in at_zero["items"]], ["req_2001"])
        self.assertEqual([item["id"] for item in at_three["items"]], ["req_2002"])

    def test_cursor_limit_and_has_more_work(self):
        clock = PmsMockClock(now_minutes=20)
        service = MockPmsService(clock=clock)

        page = service.get_requests(since=None, limit=3)

        self.assertEqual([item["id"] for item in page["items"]], ["req_2001", "req_2002", "req_2003"])
        self.assertEqual(page["next_cursor"], "c_3")
        self.assertTrue(page["has_more"])

    def test_duplicate_request_id_appears_in_feed(self):
        clock = PmsMockClock(now_minutes=20)
        service = MockPmsService(clock=clock)

        page = service.get_requests(since=None, limit=20)

        ids = [item["id"] for item in page["items"]]
        self.assertEqual(ids.count("req_2001"), 2)

    def test_failed_call_does_not_advance_or_remove_requests(self):
        clock = PmsMockClock(now_minutes=20)
        service = MockPmsService(clock=clock)
        service.fail_next("server")

        with self.assertRaises(PmsServerError):
            service.get_requests(since=None, limit=2)

        page = service.get_requests(since=None, limit=2)
        self.assertEqual([item["id"] for item in page["items"]], ["req_2001", "req_2002"])

    def test_timeout_can_be_forced(self):
        service = MockPmsService()
        service.fail_next("timeout")

        with self.assertRaises(PmsTimeout):
            service.get_rooms()

    def test_status_callback_stores_valid_statuses(self):
        service = MockPmsService()

        service.post_status("req_2001", "accepted", "accepted by robot operator")
        service.post_status("req_2001", "completed", "guest received towels")

        updates = service.status_updates_for("req_2001")
        self.assertEqual([update.status for update in updates], ["accepted", "completed"])
        self.assertEqual(updates[0].note, "accepted by robot operator")

    def test_invalid_status_is_rejected(self):
        service = MockPmsService()

        with self.assertRaises(PmsBadRequest):
            service.post_status("req_2001", "queued", "not a PMS status")

    def test_invalid_cursor_is_rejected(self):
        service = MockPmsService()

        with self.assertRaises(PmsBadRequest):
            service.get_requests(since="not-a-cursor", limit=10)


if __name__ == "__main__":
    unittest.main()
