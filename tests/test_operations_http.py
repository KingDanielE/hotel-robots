import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.dispatch import GuestDeliveryRequest
from app.domain.constants import JobSource, JobState
from app.operations.http_server import create_server
from tests.test_operations_service import make_runtime


class OperationsHttpTests(unittest.TestCase):
    def setUp(self):
        self.runtime = make_runtime()
        self.server = create_server("127.0.0.1", 0, runtime=self.runtime)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        self.agent_token = json.loads(self.get("/agent/v1/configuration")[2])["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def get(self, path: str):
        with urlopen(f"{self.base_url}{path}", timeout=2) as response:
            return response.status, response.headers, response.read()

    def post(self, path: str, payload: dict):
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **({"X-Agent-Setup-Token": self.agent_token} if path == "/agent/v1/chat" else {})},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read())

    def test_serves_web_app_and_static_assets(self):
        status, headers, body = self.get("/")
        css_status, _, css = self.get("/static/styles.css")
        js_status, _, js = self.get("/static/app.js")

        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn(b"Hotel operations", body)
        self.assertEqual(css_status, 200)
        self.assertIn(b".app-shell", css)
        self.assertEqual(js_status, 200)
        self.assertIn(b"refreshSnapshot", js)

    def test_snapshot_and_manual_control_round_trip(self):
        status, _, body = self.get("/operations/v1/snapshot")
        action_status, action = self.post(
            "/operations/v1/robots/delivery_1/state",
            {"state": "low_battery"},
        )
        _, _, audit_body = self.get("/operations/v1/audit")

        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["robots"]), 3)
        self.assertEqual(action_status, 200)
        self.assertEqual(action["robot"]["battery_pct"], 10)
        self.assertEqual(json.loads(audit_body)["events"][0]["action"], "set_robot_state")

    def test_execution_settings_round_trip(self):
        status, result = self.post("/operations/v1/execution", {"time_mode": "realtime", "completion_mode": "return_to_dock"})
        self.assertEqual(status, 200)
        self.assertTrue(result["scheduler_running"])
        _, _, body = self.get("/operations/v1/snapshot")
        self.assertEqual(json.loads(body)["execution"]["time_mode"], "realtime")
        self.assertEqual(json.loads(body)["execution"]["completion_mode"], "return_to_dock")
        with self.assertRaises(HTTPError) as error:
            self.post("/operations/v1/execution", {"time_mode": "invalid", "completion_mode": "next_task"})
        self.assertEqual(error.exception.code, 400)

    def test_chat_uses_shared_state_and_appears_in_combined_audit(self):
        self.post("/operations/v1/time/advance", {"seconds": 5})
        chat_status, chat = self.post("/agent/v1/chat", {"message": "fleet status"})
        _, _, audit_body = self.get("/operations/v1/audit")

        self.assertEqual(chat_status, 200)
        self.assertIn("Fleet status", chat["reply"])
        self.assertIn("Fleet status", chat["summary"])
        self.assertEqual(chat["status"], "information")
        self.assertTrue(chat["details"])
        self.assertTrue(chat["observed_at"])
        turn = next(item for item in json.loads(audit_body)["events"] if item["kind"] == "agent_turn")
        self.assertEqual(turn["summary"], chat["summary"])
        kinds = {item["kind"] for item in json.loads(audit_body)["events"]}
        self.assertTrue({"agent_turn", "operation"}.issubset(kinds))

    def test_invalid_control_returns_400_and_audits_failure(self):
        request = Request(
            f"{self.base_url}/operations/v1/robots/delivery_1/state",
            data=json.dumps({"state": "offline"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=2)

        self.assertEqual(raised.exception.code, 400)
        events = self.runtime.operation_audit.list_events()
        self.assertEqual(events[-1]["status"], "failed")

    def test_job_completion_endpoint(self):
        dispatched = self.runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.CHAT,
                room="304",
                item_text="2 bath towels",
            )
        )
        self.runtime.state.jobs[dispatched.job_id].transition_to(JobState.AT_DOOR)

        status, payload = self.post(
            f"/operations/v1/jobs/{dispatched.job_id}/complete",
            {"completion": "guest_received"},
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload["job"]["state"], "done")


if __name__ == "__main__":
    unittest.main()
