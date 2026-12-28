import subprocess
import unittest
from pathlib import Path


class DashboardSectionsUiTests(unittest.TestCase):
    def test_dashboard_sections_and_recovery(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(['node', str(root / 'tools/review_dashboard_sections.cjs')],
            cwd=root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
