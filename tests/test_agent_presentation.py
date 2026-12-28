import json
import subprocess
import unittest
from pathlib import Path

from app.agent.models import AgentToolCall, PlannedToolCall
from app.agent.openai_model import AgentModelError
from app.agent.presentation import present
from app.domain.constants import JobState
from app.persistence import decode, encode
from tests import test_agent_runner as runner_tests


def call(name, result=None, **arguments):
    return AgentToolCall(name=name, arguments=arguments, result=result or {})


def facts(*jobs, **domain):
    return {"domain": {"jobs": list(jobs), **domain}, "lifts": []}


def job(state="assigned", **fields):
    return {"id": "job_1", "state": state, "room": "304", "item_text": "two towels",
            "assigned_robot_id": "delivery_1", **fields}


class PresentationTests(unittest.TestCase):
    def test_job_statuses_and_visible_staff_actions(self):
        for state, expected, fields in [
            ("assigned", "accepted", {}), ("queued", "queued", {}),
            ("with_human", "handed_off", {"assigned_team": "housekeeping", "failure_reason": "Manual door"}),
            ("failed", "failed", {"failure_reason": "Robot stuck"}),
            ("failed", "cancelled", {"failure_reason": "cancelled: requested by staff"}),
            ("done", "completed", {}), ("at_door", "accepted", {}),
        ]:
            with self.subTest(state=state, expected=expected):
                response = present([call("check_job_status", job_id="job_1")], facts(job(state, **fields)))
                self.assertEqual(response["status"], expected)
                self.assertEqual(response["details"][0]["facts"][2]["value"], state.replace("_", " "))
                self.assertIn("304", response["summary"])
                if state != "done":
                    self.assertNotIn("completed", response["summary"])
                if fields.get("failure_reason"):
                    self.assertIn(fields["failure_reason"], response["summary"])
                if state == "at_door":
                    self.assertIn("Confirm Guest received", response["summary"])

    def test_rejected_clarification_and_missing_facts(self):
        for action, status in [("rejected", "failed"), ("needs_clarification", "needs_clarification")]:
            response = present([call("create_guest_delivery", {"results": [
                {"action": action, "reason": "Which room?"}]} )], facts())
            self.assertEqual(response["status"], status)
            self.assertIn("Which room?", response["summary"])
        response = present([call("check_job_status", job_id="missing")], facts())
        self.assertEqual(response["status"], "unconfirmed")
        self.assertEqual(present([], facts())["details"], [])

    def test_multiple_requests_and_error_never_disappear(self):
        response = present([call("create_guest_delivery", {"results": [
            {"action": "assigned", "job_id": "job_1"},
            {"action": "rejected", "reason": "Unsupported item"},
        ]})], facts(job()), ["Tool limit reached"])
        self.assertEqual(response["status"], "partial")
        self.assertIn("assigned", response["summary"])
        self.assertIn("Unsupported item", response["summary"])
        self.assertIn("Tool limit reached", response["summary"])
        self.assertIn("job_1", json.dumps(response["details"]))

    def test_current_facts_override_action_time_assignment(self):
        response = present([call("create_guest_delivery", {"results": [
            {"action": "assigned", "job_id": "job_1"}]})],
            facts(job("with_human", assigned_team="housekeeping", failure_reason="Lift unavailable")), changed=True)
        self.assertEqual(response["status"], "handed_off")
        self.assertNotIn("assigned", response["summary"])
        self.assertIn("housekeeping", response["summary"])
        self.assertEqual(response["details"][0]["title"], "Status update")

    def test_logistics_next_action_uses_active_workflow(self):
        for phase, state, workflow_status, action in [("awaiting_load", "assigned", "active", "Cart loaded"), ("awaiting_unload", "at_door", "completed", "Cart unloaded")]:
            response = present([call("check_job_status", job_id="job_1")], facts(
                job(state, room=None), workflows=[{"job_id": "job_1", "status": workflow_status, "phase": phase}]))
            self.assertIn(action, response["summary"])
            self.assertNotIn("is completed", response["summary"])
        response = present([call("check_job_status", job_id="job_1")], facts(
            job("failed", room=None), workflows=[{"job_id": "job_1", "status": "cancelled", "phase": "awaiting_load"}]))
        self.assertNotIn("Confirm", response["summary"])

    def test_fleet_lifts_and_handoffs_are_readable(self):
        current = facts(telemetry=[{"robot_id": "delivery_1", "state": "offline", "battery_pct": 0, "level": 1, "fault_reason": "Lost connection"}],
                        handoffs=[{"team": "maintenance", "status": "open", "reason": "Inspect robot"}])
        current["lifts"] = [{"lift_id": "1", "status": "out_of_service", "current_floor": 2}]
        for name, expected in [("check_fleet_status", "Lost connection"), ("check_lift_status", "out of service"), ("list_handoffs", "1 open")]:
            response = present([call(name)], current)
            self.assertIn(expected, response["summary"])
            self.assertTrue(response["details"])
        self.assertIn("0%", json.dumps(present([call("check_fleet_status")], current)))

    def test_reserved_lift_is_not_described_as_free(self):
        current = facts()
        current["lifts"] = [{"lift_id": "1", "status": "available", "current_floor": 0,
            "active_reservation": {"job_id": "job_1", "robot_id": "delivery_1", "state": "riding"}}]
        response = present([call("check_lift_status")], current)
        self.assertIn("reserved for job_1", response["summary"])
        self.assertIn("controller reports available", response["summary"])
        self.assertIn("Reserved for robot", json.dumps(response["details"]))

    def test_assigned_job_explains_current_priority_queue_position(self):
        current = facts(job(), lift_wait_queue=[{'job_id': 'job_1', 'robot_id': 'delivery_1',
            'lift_id': '1', 'priority': 'urgent', 'position': 2, 'sequence': 7,
            'blocking_reason': 'active_reservation'}])
        response = present([call('check_job_status', job_id='job_1')], current)
        self.assertIn('queue position 2, urgent priority', response['summary'])
        self.assertIn('Lift queue sequence', json.dumps(response['details']))

    def test_old_audit_records_decode_with_defaults(self):
        old = {"$record": "AgentTurn", "fields": {"user_message": "hello", "assistant_message": "Which room?"}}
        turn = decode(old)
        self.assertIsNone(turn.summary)
        turn.summary = "Which room?"
        self.assertEqual(decode(encode(turn)).summary, turn.summary)

    def test_operations_summary_gives_workload_counts_and_visible_lift_fault(self):
        current = facts(job(), telemetry=[], handoffs=[])
        current["lifts"] = [{"lift_id": "1", "status": "out_of_service"}]
        response = present([call("explain_operations_state")], current)
        self.assertIn("1 open jobs", response["summary"])
        self.assertIn("out of service", response["summary"])
        self.assertLessEqual(len(response["summary"].split()), 30)

    def test_runner_audits_presentation_and_preserves_legacy_reply(self):
        runner, audit, _ = runner_tests.AgentRunnerTests().make_runner()
        response = runner.handle_message("send towels to room 304")
        self.assertLessEqual(len(response.summary.split()), 30)
        self.assertIn("Created job", response.reply)
        for key in ("summary", "status", "details", "observed_at"):
            self.assertEqual(response.to_dict()[key], audit.turns[-1].to_dict()[key])

    def test_job_mutations_report_the_final_status(self):
        for name, arguments, expected in [
            ("cancel_job", {}, "cancelled"),
            ("change_job_priority", {"priority": "urgent"}, "accepted"),
            ("change_job", {"room": "305"}, "handed_off"),
            ("escalate_job", {"team": "housekeeping", "reason": "Staff requested assistance"}, "handed_off"),
            ("complete_job", {"completion": "guest_received"}, "completed"),
        ]:
            with self.subTest(name=name):
                runner, _, state = runner_tests.AgentRunnerTests().make_runner()
                response = runner.handle_message("send towels to room 304")
                job_id = response.tool_calls[0]["result"]["results"][0]["job_id"]
                if name == "complete_job":
                    state.jobs[job_id].transition_to(JobState.AT_DOOR)
                runner.model = runner_tests.ScriptedModel([PlannedToolCall(name, {"job_id": job_id, **arguments})])
                response = runner.handle_message("update the job")
                self.assertEqual(response.status, expected)
                self.assertIn(job_id, json.dumps(response.details))
                self.assertTrue(any(s["title"] == "Recorded action" for s in response.details))

    def test_two_errors_without_success_are_not_partial_success(self):
        response = present([call("create_guest_delivery", {"results": [
            {"action": "rejected", "reason": "Unsupported item"}]})], facts(), ["Provider failed"])
        self.assertEqual(response["status"], "failed")

    def test_provider_failure_after_action_preserves_success_and_error(self):
        runner, _, state = runner_tests.AgentRunnerTests().make_runner()
        class FailedAnswer(runner_tests.ScriptedModel):
            def answer(self, *args):
                raise AgentModelError("Provider disconnected")
        runner.model = FailedAnswer([PlannedToolCall("create_guest_delivery", {"room": "304", "item_text": "towels"})])
        response = runner.handle_message("send towels")
        self.assertEqual(len(state.jobs), 1)
        self.assertEqual(response.status, "partial")
        self.assertIn("Provider disconnected", response.summary)
        self.assertIn("assigned", response.summary)

    def test_early_provider_error_has_presentation(self):
        runner, audit, state = runner_tests.AgentRunnerTests().make_runner()
        class FailedPlan:
            def plan(self, *args):
                raise AgentModelError("Configure the API key")
        runner.model = FailedPlan()
        response = runner.handle_message("send towels")
        self.assertEqual(response.status, "failed")
        self.assertIn("Configure", response.summary)
        self.assertEqual(audit.turns[-1].summary, response.summary)
        self.assertFalse(state.jobs)

    def test_runner_reconciles_state_changed_by_provider(self):
        runner, _, state = runner_tests.AgentRunnerTests().make_runner()
        initial = runner.handle_message("send towels to room 304")
        job_id = initial.tool_calls[0]["result"]["results"][0]["job_id"]
        class ChangedAnswer(runner_tests.ScriptedModel):
            def answer(self, *args):
                state.jobs[job_id].transition_to(JobState.AT_DOOR)
                return "The delivery is completed."
        runner.model = ChangedAnswer([PlannedToolCall("check_job_status", {"job_id": job_id})])
        response = runner.handle_message("check the delivery")
        self.assertIn("at the door", response.summary)
        self.assertNotIn("completed", response.summary)
        self.assertEqual(response.details[0]["title"], "Status update")

    def test_chat_javascript_regressions(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(["node", str(root / "tools/review_chat_details.cjs")], cwd=root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
