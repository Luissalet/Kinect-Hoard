"""Regression tests for motion-capture take allocation."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_server


class MotionTakeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(mcp_server, "CAPTURE_DIR", self.root))

    def test_new_takes_have_distinct_directories(self):
        timestamp = datetime(2026, 1, 2, 3, 4, 5)
        with patch.object(mcp_server, "datetime", wraps=datetime) as clock:
            clock.now.return_value = timestamp
            first = mcp_server._mocap_take("", create=True)
            second = mcp_server._mocap_take("", create=True)
        self.assertNotEqual(first, second)
        self.assertEqual({first, second}, set(mcp_server._mocap_takes()))
        self.assertEqual(mcp_server._mocap_take(first.name), first)


if __name__ == "__main__":
    unittest.main(verbosity=2)
