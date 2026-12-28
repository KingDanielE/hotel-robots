import threading
import unittest

from app.agent.configuration import AgentConfiguration
from app.agent.openai_model import OpenAIResponsesAgentModel
from app.operations.runtime import create_runtime
from app.pms.mock_service import MockPmsService
from tests.agent_setup_browser_fixture import Controls, make_fixture_adapter
from tests.test_operations_service import FakeLiftClient


class ScriptedOpenAI(OpenAIResponsesAgentModel):
    def __init__(self, *, api_key, model="gpt-5.4-mini-2026-03-17", started=None, release=None):
        super().__init__(api_key=api_key, model=model)
        self.started, self.release = started, release
        self.requests = []

    def _post(self, payload):
        self.requests.append(payload)
        if len(self.requests) == 1:
            if self.started:
                self.started.set()
                self.release.wait(3)
            return {"id":"response-a", "output":[{"type":"function_call", "name":"check_fleet_status", "arguments":"{}", "call_id":"call-a"}]}
        return {"id":"response-b", "output_text":"Fleet checked"}


class ProviderRuntimeTests(unittest.TestCase):
    def test_chat_switches_providers_with_their_environment_credentials(self):
        keys = {"openai":"TEST-ENV-OPENAI-AAAA", "anthropic":"TEST-ENV-CLAUDE-BBBB",
                "gemini":"TEST-ENV-GEMINI-CCCC"}
        captured = []
        controls = Controls()
        def factory(selection):
            captured.append(selection)
            return make_fixture_adapter(selection, controls)
        config = AgentConfiguration.from_environment({
            "OPENAI_API_KEY":keys["openai"], "ANTHROPIC_API_KEY":keys["anthropic"],
            "GEMINI_API_KEY":keys["gemini"]}, factory=factory)
        runtime = create_runtime(agent_configuration=config,
            lift_clients={"1":FakeLiftClient("1"), "2":FakeLiftClient("2")},
            pms_service=MockPmsService(failure_rate=0, timeout_rate=0))
        revision = 0
        for provider in ("openai", "anthropic", "gemini", "openai"):
            status = config.activate(provider, expected_revision=revision)
            revision = status["revision"]
            if provider == "gemini":
                status = config.set_model(provider, "custom-gemini-model", expected_revision=revision)
                revision = status["revision"]
            result = runtime.agent_runner.handle_message("fleet status")
            self.assertEqual(result.status, "information")
            self.assertEqual(captured[-1][0], provider)
            self.assertEqual(captured[-1][1], keys[provider])
            self.assertEqual(captured[-1][2], status["providers"][provider]["model"])
            self.assertEqual(runtime.agent_audit.list_turns()[-1]["provider"], provider)
            self.assertEqual(runtime.agent_audit.list_turns()[-1]["model"], captured[-1][2])

    def test_turn_keeps_startup_key_and_next_turn_uses_new_model(self):
        started, release = threading.Event(), threading.Event()
        adapters = []
        def factory(selection):
            adapter = ScriptedOpenAI(api_key=selection[1], model=selection[2], started=started if not adapters else None,
                                     release=release if not adapters else None)
            adapters.append(adapter)
            return adapter
        config = AgentConfiguration.from_environment({"OPENAI_API_KEY":"TEST-VALID-AAAA"}, factory=factory)
        runtime = create_runtime(agent_configuration=config,
            lift_clients={"1":FakeLiftClient("1"), "2":FakeLiftClient("2")},
            pms_service=MockPmsService(failure_rate=0, timeout_rate=0))
        responses = []
        worker = threading.Thread(target=lambda: responses.append(runtime.agent_runner.handle_message("fleet status")))
        worker.start()
        self.assertTrue(started.wait(3))
        config.set_model("openai", "my-model-v2", expected_revision=0)
        release.set()
        worker.join(3)
        self.assertEqual(adapters[0].api_key, "TEST-VALID-AAAA")
        self.assertEqual(len(responses[0].tool_calls), 1)
        self.assertEqual(runtime.agent_audit.list_turns()[0]["provider"], "openai")
        runtime.agent_runner.handle_message("fleet status")
        self.assertEqual(adapters[1].api_key, "TEST-VALID-AAAA")
        self.assertEqual(adapters[1].model, "my-model-v2")
        self.assertTrue(all(request["model"] == "my-model-v2" for request in adapters[1].requests))
        self.assertEqual(len(runtime.agent_runner._conversation_history), 1)


if __name__ == "__main__":
    unittest.main()
