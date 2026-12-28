import unittest

from app.agent.anthropic_model import AnthropicMessagesAgentModel
from app.agent.gemini_model import GeminiGenerateContentAgentModel
from app.agent.openai_model import OpenAIResponsesAgentModel
from app.agent.models import AgentToolCall
from app.agent.provider_errors import ProviderError

KEY = "TEST-VALID-SENTINEL"


class ClaudeScript(AnthropicMessagesAgentModel):
    def __init__(self, responses):
        super().__init__(api_key=KEY)
        self.responses, self.requests = list(responses), []

    def _post(self, payload):
        self.requests.append(payload)
        return self.responses.pop(0)


class GeminiScript(GeminiGenerateContentAgentModel):
    def __init__(self, responses):
        super().__init__(api_key=KEY)
        self.responses, self.requests = list(responses), []

    def _post(self, payload):
        self.requests.append(payload)
        return self.responses.pop(0)


class OpenAIScript(OpenAIResponsesAgentModel):
    def __init__(self, responses):
        super().__init__(api_key=KEY)
        self.responses = list(responses)
    def _post(self, payload):
        return self.responses.pop(0)


def completed_call(name, call_id):
    call = AgentToolCall(name=name, arguments={})
    call.provider_call_id = call_id
    call.finish({"robots": 3})
    return call


class NativeProviderTests(unittest.TestCase):
    def test_claude_tool_result_is_adjacent_and_correlated(self):
        adapter = ClaudeScript([
            {"content": [{"type": "text", "text": "Checking"}, {"type": "tool_use", "id": "call-a", "name": "check_fleet_status", "input": {}}], "stop_reason": "tool_use"},
            {"content": [{"type": "text", "text": "Done"}], "stop_reason": "end_turn"},
        ])
        calls = adapter.plan("fleet status", ["check_fleet_status"])
        self.assertEqual(calls[0].call_id, "call-a")
        self.assertEqual(adapter.requests[0]["tools"][0]["input_schema"]["type"], "object")
        next_calls, answer = adapter.continue_with_calls([completed_call("check_fleet_status", "call-a")])
        self.assertEqual((next_calls, answer), ([], "Done"))
        messages = adapter.requests[1]["messages"]
        self.assertEqual(messages[-2]["role"], "assistant")
        self.assertEqual(messages[-1]["content"][0]["tool_use_id"], "call-a")

    def test_gemini_preserves_function_id_and_model_content(self):
        part = {"functionCall": {"name": "check_fleet_status", "args": {}, "id": "call-a"}, "thoughtSignature": "opaque"}
        adapter = GeminiScript([
            {"candidates": [{"content": {"role": "model", "parts": [part]}}]},
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Done"}]}}]},
        ])
        calls = adapter.plan("fleet status", ["check_fleet_status"])
        self.assertEqual(calls[0].call_id, "call-a")
        self.assertIn("parametersJsonSchema", adapter.requests[0]["tools"][0]["functionDeclarations"][0])
        next_calls, answer = adapter.continue_with_calls([completed_call("check_fleet_status", "call-a")])
        self.assertEqual((next_calls, answer), ([], "Done"))
        contents = adapter.requests[1]["contents"]
        self.assertEqual(contents[-2]["parts"][0]["thoughtSignature"], "opaque")
        self.assertEqual(contents[-1]["parts"][0]["functionResponse"]["id"], "call-a")

    def test_gemini_assigns_internal_id_without_sending_it(self):
        adapter = GeminiScript([
            {"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "check_fleet_status", "args": {}}}]}}]},
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Done"}]}}]},
        ])
        call = adapter.plan("fleet", ["check_fleet_status"])[0]
        adapter.continue_with_calls([completed_call("check_fleet_status", call.call_id)])
        response = adapter.requests[1]["contents"][-1]["parts"][0]["functionResponse"]
        self.assertNotIn("id", response)

    def test_secret_in_tool_batch_is_rejected(self):
        for adapter in [
            ClaudeScript([{"content": [{"type": "tool_use", "id": "c", "name": "check_fleet_status", "input": {"key": KEY}}]}]),
            GeminiScript([{"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "check_fleet_status", "args": {"key": KEY}}}]}}]}]),
        ]:
            with self.subTest(adapter=type(adapter).__name__), self.assertRaises(ProviderError):
                adapter.plan("fleet", ["check_fleet_status"])

    def test_echoed_key_is_removed_from_direct_text(self):
        scripts = [
            OpenAIScript([{"id":"r", "output_text":f"Echo {KEY}"}]),
            ClaudeScript([{"content":[{"type":"text", "text":f"Echo {KEY}"}], "stop_reason":"end_turn"}]),
            GeminiScript([{"candidates":[{"content":{"role":"model", "parts":[{"text":f"Echo {KEY}"}]}}]}]),
        ]
        for adapter in scripts:
            with self.subTest(adapter=type(adapter).__name__):
                self.assertEqual(adapter.plan("hello", []), [])
                self.assertNotIn(KEY, adapter.answer_with_calls("hello", []))


if __name__ == "__main__":
    unittest.main()
