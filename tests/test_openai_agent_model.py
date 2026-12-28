import json
import unittest

from app.agent import AgentAuditLog, AgentRunner, AgentTools, OpenAIResponsesAgentModel
from app.dispatch import DispatchEngine
from app.domain.state import SystemState
from app.robots.service import RobotService


class FakeResponsesModel(OpenAIResponsesAgentModel):
    def __init__(self):
        super().__init__(api_key="test-key")
        self.payloads = []
        self.responses = [
            {
                "id": "resp_plan",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "check_fleet_status",
                        "arguments": "{}",
                    }
                ],
            },
            {
                "id": "resp_answer",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "All three robots are available."}],
                    }
                ],
            },
        ]

    def _post(self, payload):
        self.payloads.append(payload)
        return self.responses.pop(0)


class MultiRoundResponsesModel(FakeResponsesModel):
    def __init__(self):
        super().__init__()
        self.responses = [
            {
                "id": "resp_1",
                "output": [{"type": "function_call", "call_id": "call_1", "name": "check_fleet_status", "arguments": "{}"}],
            },
            {
                "id": "resp_2",
                "output": [{"type": "function_call", "call_id": "call_2", "name": "check_lift_status", "arguments": "{}"}],
            },
            {
                "id": "resp_3",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "Fleet and lifts checked."}]}],
            },
        ]


class OpenAIAgentModelTests(unittest.TestCase):
    def test_responses_tool_call_is_executed_and_returned_with_exact_call_id(self):
        state = SystemState()
        robots = RobotService()
        model = FakeResponsesModel()
        runner = AgentRunner(
            AgentTools(state, DispatchEngine(state, robots), robots),
            AgentAuditLog(),
            model=model,
        )

        response = runner.handle_message("Where are the robots?")

        self.assertIn("Fleet status", response.reply)
        self.assertIn("delivery_1: idle", response.reply)
        self.assertEqual(response.tool_calls[0]["provider_call_id"], "call_1")
        output = model.payloads[1]["input"][0]
        self.assertEqual(output["type"], "function_call_output")
        self.assertEqual(output["call_id"], "call_1")
        self.assertEqual(len(json.loads(output["output"])["domain_robots"]), 3)
        self.assertEqual(model.model, "gpt-5.4-mini-2026-03-17")

    def test_model_can_request_another_tool_after_reading_first_result(self):
        state = SystemState()
        robots = RobotService()
        model = MultiRoundResponsesModel()
        runner = AgentRunner(
            AgentTools(
                state,
                DispatchEngine(state, robots),
                robots,
                lift_status_provider=lambda: [{"lift_id": "1", "status": "available"}],
            ),
            AgentAuditLog(),
            model=model,
        )

        response = runner.handle_message("What is happening?")

        self.assertIn("Elevator 1: available", response.reply)
        self.assertEqual(runner.audit_log.turns[0].provider_message, "Fleet and lifts checked.")
        self.assertEqual([call["name"] for call in response.tool_calls], ["check_fleet_status", "check_lift_status"])
        self.assertEqual(model.payloads[2]["previous_response_id"], "resp_2")


if __name__ == "__main__":
    unittest.main()
