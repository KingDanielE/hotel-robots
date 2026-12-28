import unittest

from app.agent.configuration import AgentConfiguration
from app.agent.provider_errors import ConfigurationError
from app.agent.provider_factory import DEFAULT_MODELS, KEY_VARIABLES, PROVIDER_MODEL_CHOICES
from app.agent.runner import HeuristicAgentModel

KEYS = {"openai": "TEST-SECRET-OPENAI-AAAA", "gemini": "TEST-SECRET-GEMINI-BBBB",
        "anthropic": "TEST-SECRET-CLAUDE-CCCC"}
ENVIRONMENT = {KEY_VARIABLES[provider]: key for provider, key in KEYS.items()}


class ConfigurationTests(unittest.TestCase):
    def test_each_provider_uses_only_its_startup_environment_key(self):
        captured = []
        config = AgentConfiguration.from_environment(ENVIRONMENT,
            factory=lambda selection: captured.append(selection) or object())
        revision = 0
        for provider in ("openai", "anthropic", "gemini", "openai"):
            status = config.activate(provider, expected_revision=revision)
            revision = status["revision"]
            turn = config.capture_turn()
            self.assertEqual(turn.provider, provider)
            self.assertEqual(captured[-1][:3], (provider, KEYS[provider], DEFAULT_MODELS[provider]))
            self.assertNotIn(KEYS[provider], str(status))
            self.assertNotIn(KEYS[provider], repr(turn))
        self.assertEqual(len(captured), 4)

    def test_missing_key_for_each_provider_never_falls_back(self):
        for provider in DEFAULT_MODELS:
            with self.subTest(provider=provider):
                config = AgentConfiguration.from_environment({})
                status = config.activate(provider, expected_revision=0)
                self.assertFalse(status["providers"][provider]["configured"])
                self.assertEqual(status["providers"][provider]["environment_variable"], KEY_VARIABLES[provider])
                self.assertFalse(status["chat_available"])
                turn = config.capture_turn()
                with self.assertRaisesRegex(Exception, KEY_VARIABLES[provider]):
                    turn.adapter.plan("fleet status", [])

    def test_native_adapters_receive_their_own_environment_keys(self):
        config = AgentConfiguration.from_environment(ENVIRONMENT)
        revision = 0
        for provider in ("openai", "anthropic", "gemini"):
            config.activate(provider, expected_revision=revision)
            revision += 1
            adapter = config.capture_turn().adapter
            self.assertEqual(adapter.api_key, KEYS[provider])
            self.assertEqual(adapter.model, DEFAULT_MODELS[provider])

    def test_custom_model_uses_environment_key_and_is_not_allowlisted(self):
        captured = []
        config = AgentConfiguration.from_environment(ENVIRONMENT,
            factory=lambda selection: captured.append(selection) or object())
        initial = config.public_status()
        for provider, options in PROVIDER_MODEL_CHOICES.items():
            self.assertEqual(initial["providers"][provider]["model_options"], list(options))
            self.assertEqual(initial["providers"][provider]["model"], DEFAULT_MODELS[provider])
        status = config.set_model("openai", "my-model-v2", expected_revision=0)
        self.assertEqual(status["providers"]["openai"]["model"], "my-model-v2")
        self.assertNotIn("my-model-v2", PROVIDER_MODEL_CHOICES["openai"])
        self.assertEqual(config.capture_turn().model, "my-model-v2")
        self.assertEqual(captured[-1][:3], ("openai", KEYS["openai"], "my-model-v2"))

    def test_model_change_invalidates_old_call_result(self):
        config = AgentConfiguration.from_environment(ENVIRONMENT)
        old_turn = config.capture_turn()
        config.set_model("openai", "my-model-v2", expected_revision=0)
        config.record_call_result("openai", old_turn.credential_version, "credential_rejected")
        self.assertTrue(config.public_status()["chat_available"])
        self.assertEqual(config.public_status()["providers"]["openai"]["verification"], "unchecked")

    def test_invalid_model_and_conflict_do_not_change_selection(self):
        config = AgentConfiguration.from_environment(ENVIRONMENT)
        with self.assertRaises(ConfigurationError) as error:
            config.set_model("openai", "models/bad", expected_revision=0)
        self.assertEqual(error.exception.code, "invalid_model")
        config.activate("gemini", expected_revision=0)
        with self.assertRaises(ConfigurationError) as error:
            config.activate("anthropic", expected_revision=0)
        self.assertEqual(error.exception.code, "configuration_conflict")
        self.assertEqual(config.public_status()["active_provider"], "gemini")

    def test_restart_recaptures_environment_and_drops_ui_model_choice(self):
        config = AgentConfiguration.from_environment(ENVIRONMENT)
        config.set_model("openai", "my-model-v2", expected_revision=0)
        config.activate("gemini", expected_revision=1)
        restarted = AgentConfiguration.from_environment(ENVIRONMENT)
        self.assertEqual(restarted.public_status()["active_provider"], "openai")
        self.assertEqual(restarted.public_status()["providers"]["openai"]["model"], DEFAULT_MODELS["openai"])
        self.assertTrue(restarted.public_status()["providers"]["openai"]["configured"])

    def test_offline_mode_needs_no_key(self):
        config = AgentConfiguration.from_environment({"HOTEL_AGENT_MODE": "offline"})
        self.assertTrue(config.public_status()["chat_available"])
        self.assertIsInstance(config.capture_turn().adapter, HeuristicAgentModel)
        config.activate("gemini", expected_revision=0)
        self.assertTrue(config.public_status()["chat_available"])
        self.assertIsInstance(config.capture_turn().adapter, HeuristicAgentModel)


if __name__ == "__main__":
    unittest.main()
