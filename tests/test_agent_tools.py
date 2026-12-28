import unittest

from app.agent import AgentToolError, AgentTools
from app.dispatch import DispatchEngine
from app.domain.constants import JobSource, JobState, RobotState
from app.domain.state import SystemState
from app.robots.service import RobotService


class AgentToolTests(unittest.TestCase):
    def make_tools(self):
        state = SystemState()
        robot_service = RobotService()
        dispatch = DispatchEngine(state, robot_service)
        return AgentTools(state, dispatch, robot_service), state, robot_service

    def test_create_guest_delivery_uses_dispatch_rules_and_live_assignment(self):
        tools, state, robot_service = self.make_tools()

        result = tools.call(
            "create_guest_delivery",
            {"room": "304", "item_text": "2 bath towels", "source": "pms", "pms_request_id": "req_agent_1"},
        )

        dispatch = result["results"][0]
        self.assertEqual(dispatch["action"], "assigned")
        self.assertEqual(dispatch["robot_id"], "delivery_1")
        self.assertEqual(state.jobs[dispatch["job_id"]].source, JobSource.PMS)
        self.assertEqual(robot_service.get("delivery_1").current_job_id, dispatch["job_id"])
        self.assertIn({"type": "job_created", "job_id": dispatch["job_id"]}, result["state_changes"])

    def test_invalid_room_and_unsupported_item_create_no_job(self):
        tools, state, _robot_service = self.make_tools()

        invalid_room = tools.call(
            "create_guest_delivery",
            {"room": "3??", "item_text": "water", "source": "chat"},
        )
        unsupported_item = tools.call(
            "create_guest_delivery",
            {"room": "304", "item_text": "ice bucket", "source": "chat"},
        )

        self.assertEqual(invalid_room["results"][0]["action"], "needs_clarification")
        self.assertEqual(unsupported_item["results"][0]["action"], "rejected")
        self.assertEqual(state.jobs, {})

    def test_create_logistics_run_goes_to_logistics_robot(self):
        tools, state, robot_service = self.make_tools()

        result = tools.call(
            "create_logistics_run",
            {
                "origin_point": "STORE",
                "destination_point": "SERVICE_ROOM",
                "target_level": 4,
                "load_description": "fresh linens",
            },
        )

        dispatch = result["results"][0]
        self.assertEqual(dispatch["action"], "assigned")
        self.assertEqual(dispatch["robot_id"], "logistics_1")
        self.assertEqual(state.jobs[dispatch["job_id"]].state, JobState.ASSIGNED)
        self.assertEqual(robot_service.get("logistics_1").current_job_id, dispatch["job_id"])

    def test_cancel_assigned_job_retains_cargo_for_physical_recovery(self):
        tools, _state, robot_service = self.make_tools()
        created = tools.call(
            "create_guest_delivery",
            {"room": "304", "item_text": "2 bath towels", "source": "chat"},
        )
        job_id = created["results"][0]["job_id"]

        cancelled = tools.call("cancel_job", {"job_id": job_id, "reason": "duplicate staff request"})

        self.assertEqual(cancelled["action"], "cancelled")
        self.assertEqual(robot_service.get("delivery_1").current_job_id, job_id)
        self.assertTrue(robot_service.get("delivery_1").laden)

    def test_report_robot_fault_creates_human_and_maintenance_handoffs(self):
        tools, state, robot_service = self.make_tools()
        created = tools.call(
            "create_guest_delivery",
            {"room": "304", "item_text": "2 bath towels", "source": "chat"},
        )
        robot_id = created["results"][0]["robot_id"]

        fault = tools.call(
            "report_robot_fault",
            {"robot_id": robot_id, "fault": "lost", "reason": "wrong map after lift", "lift_id": "1", "floor": 3},
        )

        self.assertEqual({result["team"] for result in fault["results"]}, {"housekeeping", "maintenance"})
        self.assertEqual(state.robots[robot_id].state, RobotState.LOST)
        self.assertEqual(robot_service.get(robot_id).state.value, "lost")

    def test_live_status_and_explanation_are_read_from_state(self):
        tools, _state, _robot_service = self.make_tools()
        created = tools.call(
            "create_guest_delivery",
            {"room": "304", "item_text": "2 bath towels", "source": "chat"},
        )
        job_id = created["results"][0]["job_id"]

        status = tools.call("check_fleet_status")
        explanation = tools.call("explain_decision", {"job_id": job_id})

        self.assertEqual(status["open_jobs"][0]["job_id"], job_id)
        self.assertEqual(explanation["explanation"]["job"]["job_id"], job_id)
        self.assertTrue(explanation["explanation"]["history"])

    def test_unknown_tool_is_rejected(self):
        tools, _state, _robot_service = self.make_tools()

        with self.assertRaises(AgentToolError):
            tools.call("override_safety_rules", {})


if __name__ == "__main__":
    unittest.main()
