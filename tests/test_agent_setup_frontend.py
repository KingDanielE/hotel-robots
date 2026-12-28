import subprocess
import unittest


class AgentSetupFrontendTests(unittest.TestCase):
    def test_setup_controller_regressions(self):
        subprocess.run(["node", "tools/review_agent_setup.cjs"], check=True, timeout=20)


if __name__ == "__main__":
    unittest.main()
