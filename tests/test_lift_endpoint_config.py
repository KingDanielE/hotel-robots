import unittest
from unittest.mock import patch

from app.agent.runner import HeuristicAgentModel
from app.operations.runtime import create_runtime
from app.pms.mock_service import MockPmsService


class LiftEndpointConfigTests(unittest.TestCase):
    def test_operations_uses_documented_isolated_lift_url(self):
        with patch.dict('os.environ', {'ATLANTIC_LIFT_BASE_URL': 'http://127.0.0.1:18420'}):
            runtime = create_runtime(agent_model=HeuristicAgentModel(),
                pms_service=MockPmsService(requests=[]))
        try:
            self.assertEqual({client.base_url for client in runtime.lift_orchestrator.lift_clients.values()},
                {'http://127.0.0.1:18420'})
        finally:
            runtime.operations.close()


if __name__ == '__main__':
    unittest.main()
