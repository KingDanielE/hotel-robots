import threading
import unittest

from app.pms.client import PmsClient
from app.pms.errors import PmsNotFound, PmsServerError, PmsTimeout
from app.pms.http_server import create_server
from app.pms.mock_service import MockPmsService, PmsMockClock


class PmsHttpTests(unittest.TestCase):
    def setUp(self):
        self.service = MockPmsService(
            clock=PmsMockClock(now_minutes=20),
            failure_rate=0,
            timeout_rate=0,
        )
        self.server = create_server(
            "127.0.0.1",
            0,
            service=self.service,
            seconds_per_simulated_minute=None,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.client = PmsClient(base_url=f"http://{host}:{port}")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_required_http_endpoints_round_trip(self):
        clock = self.client.set_clock(20)
        rooms = self.client.get_rooms()
        page = self.client.get_requests(since=None, limit=2)
        update = self.client.post_status("req_2001", "accepted", "robot assigned")

        self.assertEqual(clock["now_minutes"], 20)
        self.assertEqual(len(rooms["rooms"]), 120)
        self.assertEqual([item["id"] for item in page["items"]], ["req_2001", "req_2002"])
        self.assertTrue(page["has_more"])
        self.assertEqual(update["status"], "accepted")

    def test_unknown_request_status_returns_not_found(self):
        with self.assertRaises(PmsNotFound):
            self.client.post_status("req_missing", "rejected", "unknown request")

    def test_http_500_and_no_reply_timeout_are_exposed_to_client(self):
        self.service.fail_next("server")
        with self.assertRaises(PmsServerError):
            self.client.get_rooms()

        self.service.fail_next("timeout")
        with self.assertRaises(PmsTimeout):
            self.client.get_rooms()


if __name__ == "__main__":
    unittest.main()
