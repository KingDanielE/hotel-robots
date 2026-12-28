import json
import tempfile
import unittest
from pathlib import Path

from app.agent.configuration import AgentConfiguration
from app.operations.runtime import create_runtime
from app.pms.mock_service import MockPmsService
from tests.test_operations_service import FakeLiftClient
from tests.test_provider_runtime import ScriptedOpenAI

SENTINEL = "TEST-VALID-SECRET-SENTINEL-79A"


class SecretHandlingTests(unittest.TestCase):
    def test_environment_key_is_absent_from_checkpoint_and_database_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "state.sqlite3"
            config = AgentConfiguration.from_environment({"OPENAI_API_KEY": SENTINEL},
                factory=lambda selection: ScriptedOpenAI(api_key=selection[1], model=selection[2]))
            runtime = create_runtime(agent_configuration=config,
                lift_clients={"1":FakeLiftClient("1"), "2":FakeLiftClient("2")},
                pms_service=MockPmsService(failure_rate=0, timeout_rate=0),
                database_path=str(database), start_execution=False)
            config.set_model("openai", "my-model-v2", expected_revision=0)
            runtime.agent_runner.handle_message("fleet status")
            self.assertNotIn(SENTINEL, json.dumps(config.public_status()))
            captured = runtime.state.store.capture()
            self.assertNotIn(SENTINEL, json.dumps(captured, default=str))
            self.assertNotIn(SENTINEL, json.dumps(runtime.operations.snapshot(), default=str))
            self.assertNotIn(SENTINEL, json.dumps(runtime.operations.combined_audit(), default=str))
            runtime.state.checkpoint()
            runtime.operations.close()
            for file in Path(folder).iterdir():
                if file.is_file():
                    self.assertNotIn(SENTINEL.encode(), file.read_bytes(), file.name)


if __name__ == "__main__":
    unittest.main()
