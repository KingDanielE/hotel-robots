import subprocess
import unittest
from pathlib import Path


class LiftQueueUiTests(unittest.TestCase):
    def test_dashboard_uses_current_order_and_priority(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(['node', str(root / 'tools/review_lift_queue_ui.cjs')],
            cwd=root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
