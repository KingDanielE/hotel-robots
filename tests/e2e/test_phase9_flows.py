import time
import unittest

from tests.e2e.harness import Phase9Harness


class Phase9EndToEndFlows(unittest.TestCase):
    def setUp(self):
        self.harness = Phase9Harness()
        if 'pms_seed' not in self._testMethodName:
            self.harness.pms_service.requests = []

    def tearDown(self):
        self.harness.close()

    def test_pms_seed_feed_from_towels_through_duplicate(self):
        first_poll = self.harness.post("/operations/v1/time/advance", {"seconds": 60})
        self.assertEqual(first_poll["pms"]["processed"], 1)
        towel_job = self.harness.wait_for(
            lambda snapshot: next(
                (job for job in snapshot["jobs"] if job["pms_request_id"] == "req_2001" and job["state"] == "at_door"),
                None,
            ),
            message="room 304 towels at the guest door",
        )
        self.harness.post(
            f"/operations/v1/jobs/{towel_job['job_id']}/complete",
            {"completion": "guest_received"},
        )

        feed = self.harness.post("/operations/v1/time/advance", {"seconds": 900})
        self.assertEqual(feed["pms"]["processed"], 6)
        self.assertEqual(feed["pms"]["duplicates"], 1)
        self.assertEqual(len(self.harness.runtime.state.processed_pms_request_ids), 7)

        self.assertIsNone(self.harness.job_for_pms("req_2002"))
        self.assertIsNone(self.harness.job_for_pms("req_2004"))
        self.assertIsNone(self.harness.job_for_pms("req_2005"))
        self.assertIsNone(self.harness.job_for_pms("req_2007"))
        self.assertEqual(self.harness.job_for_pms("req_2003")["assigned_team"], "housekeeping")

        statuses = {
            request_id: [update.status for update in self.harness.pms_service.status_updates_for(request_id)]
            for request_id in ("req_2001", "req_2002", "req_2004", "req_2005", "req_2007")
        }
        self.assertEqual(statuses["req_2001"][-1], "completed")
        self.assertEqual(statuses["req_2002"], ["rejected"])
        self.assertEqual(statuses["req_2004"], ["rejected"])
        self.assertEqual(statuses["req_2005"], ["rejected"])
        self.assertEqual(statuses["req_2007"], ["rejected"])

    def test_chat_logistics_requires_load_and_unload_acknowledgements(self):
        response = self.harness.post(
            "/agent/v1/chat",
            {
                "message": "send fresh linens from store to service room on level 4",
                "conversation_id": "logistics-flow",
            },
        )
        result = response["tool_calls"][0]["result"]["results"][0]
        self.assertEqual(result["action"], "assigned")
        self.assertEqual(result["robot_id"], "logistics_1")
        job_id = result["job_id"]

        self.harness.post("/operations/v1/time/advance", {"seconds": 1})
        waiting = self.harness.wait_for(
            lambda snapshot: next(
                (job for job in snapshot["jobs"] if job["job_id"] == job_id and job["workflow"]["phase"] == "awaiting_load"),
                None,
            ),
            message="logistics cart load acknowledgement",
        )
        self.assertEqual(waiting["state"], "assigned")
        self.harness.post(f"/operations/v1/jobs/{job_id}/loaded")
        self.harness.wait_for(
            lambda snapshot: next(
                (job for job in snapshot["jobs"] if job["job_id"] == job_id and job["state"] == "at_door"),
                None,
            ),
            message="logistics cart at service room",
        )
        self.harness.post(
            f"/operations/v1/jobs/{job_id}/complete",
            {"completion": "cart_unloaded"},
        )
        final = self.harness.get(f"/operations/v1/jobs/{job_id}")
        self.assertEqual(final["job"]["state"], "done")
        self.assertEqual(final["job"]["origin_level"], 1)
        self.assertEqual(final["job"]["destination_level"], 4)

    def test_robot_failure_mid_job_is_responsive_and_explained_from_live_state(self):
        self.harness.close()
        self.harness = Phase9Harness(block_destination=True)
        self.harness.pms_service.requests = []
        result = self.harness.create_delivery()
        job_id = result["job_id"]
        self.harness.post("/operations/v1/time/advance", {"seconds": 1})
        self.assertTrue(self.harness.lifts["1"].destination_waiting.wait(2))

        started = time.monotonic()
        self.harness.post(
            f"/operations/v1/robots/{result['robot_id']}/fail-current-job",
            {"reason": "wheel encoder blocked during delivery"},
        )
        self.assertLess(time.monotonic() - started, 1.0)
        failed = self.harness.get(f"/operations/v1/jobs/{job_id}")["job"]
        self.assertEqual(failed["state"], "with_human")
        self.assertEqual(failed["assigned_team"], "housekeeping")

        explanation = self.harness.post(
            "/agent/v1/chat",
            {"message": "what's happening and why?", "conversation_id": "phase9"},
        )
        self.assertEqual(explanation["tool_calls"][0]["name"], "explain_operations_state")
        self.assertIn("wheel encoder blocked during delivery", explanation["reply"])
        self.assertIn("housekeeping handoff", explanation["reply"])

    def test_elevator_out_of_service_mid_job_creates_both_handoffs(self):
        self.harness.close()
        self.harness = Phase9Harness(block_destination=True)
        self.harness.pms_service.requests = []
        result = self.harness.create_delivery(room="304", item="water")
        job_id = result["job_id"]
        self.harness.post("/operations/v1/time/advance", {"seconds": 1})
        self.assertTrue(self.harness.lifts["1"].destination_waiting.wait(2))

        started = time.monotonic()
        self.harness.post("/operations/v1/lifts/1/out-of-service", {"seconds": 90})
        self.assertLess(time.monotonic() - started, 1.0)
        self.harness.wait_for(
            lambda snapshot: len([handoff for handoff in snapshot["handoffs"] if handoff["job_id"] == job_id]) >= 2,
            message="housekeeping and maintenance lift-failure handoffs",
        )
        snapshot = self.harness.get("/operations/v1/snapshot")
        teams = {handoff["team"] for handoff in snapshot["handoffs"] if handoff["job_id"] == job_id}
        self.assertEqual(teams, {"housekeeping", "maintenance"})
        self.assertEqual(self.harness.get(f"/operations/v1/jobs/{job_id}")["job"]["state"], "with_human")


if __name__ == "__main__":
    unittest.main()
