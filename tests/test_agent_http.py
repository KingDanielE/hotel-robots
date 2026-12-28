import json
import os
import threading
import unittest
from urllib.request import Request, urlopen

from app.agent.http_server import create_server


class AgentHttpTests(unittest.TestCase):
    def setUp(self):
        self.previous_mode = os.environ.get("HOTEL_AGENT_MODE")
        os.environ["HOTEL_AGENT_MODE"] = "offline"
        self.server = create_server("127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        if self.previous_mode is None:
            os.environ.pop("HOTEL_AGENT_MODE", None)
        else:
            os.environ["HOTEL_AGENT_MODE"] = self.previous_mode

    def test_chat_endpoint_returns_response_and_audit_turn(self):
        request = Request(
            f"{self.base_url}/agent/v1/chat",
            data=json.dumps({"message": "fleet status"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read())

        with urlopen(f"{self.base_url}/agent/v1/audit", timeout=2) as response:
            audit = json.loads(response.read())

        self.assertIn("Fleet status", payload["reply"])
        self.assertIn("Fleet status", payload["summary"])
        self.assertEqual(payload["status"], "information")
        self.assertTrue(payload["details"])
        self.assertTrue(payload["observed_at"])
        self.assertEqual(len(audit["turns"]), 1)
        self.assertEqual(audit["turns"][0]["id"], payload["turn_id"])
        self.assertEqual(audit["turns"][0]["summary"], payload["summary"])
        self.assertEqual(audit["turns"][0]["details"], payload["details"])


if __name__ == "__main__":
    unittest.main()
