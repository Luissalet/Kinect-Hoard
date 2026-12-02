"""Regression tests for background worker launch failures."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_server


class BackgroundJobTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(mcp_server, "CAPTURE_DIR", self.root))

    def test_launch_failure_clears_running_state_and_allows_retry(self):
        take = mcp_server._mocap_take("mocap-fixture", create=True)
        with (
            patch.object(mcp_server, "_mocap_command", return_value=["synthetic-worker"]),
            patch.object(mcp_server.subprocess, "Popen", side_effect=OSError("test launch failure")) as launch,
        ):
            with self.assertRaisesRegex(OSError, "test launch failure"):
                mcp_server._mocap_start(take, "record", [])
            self.assertEqual(mcp_server.mocap_status(take.name)["jobs"]["record"]["state"], "error")
            launch.side_effect = None
            launch.return_value.pid = 42
            self.assertEqual(mcp_server._mocap_start(take, "record", [])["pid"], 42)
            self.assertEqual(launch.call_count, 2)


    def test_refine_unavailable_command_does_not_leave_running_state(self):
        take = self.root / "live-fixture"
        take.mkdir()
        (take / "session.khr").touch()
        (take / "live.scan.json").write_text("{}", encoding="utf-8")
        with patch.object(mcp_server, "_scan_command", side_effect=RuntimeError("test missing engine")) as command:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "test missing engine"):
                    mcp_server.refine_live_scan(take.name)
                self.assertEqual(mcp_server.refine_status(take.name)["state"], "not_started")
        self.assertEqual(command.call_count, 2)

    def test_refine_launch_failure_clears_running_state(self):
        take = self.root / "live-fixture"
        take.mkdir()
        (take / "session.khr").touch()
        (take / "live.scan.json").write_text("{}", encoding="utf-8")
        with (
            patch.object(mcp_server, "_scan_command", return_value=["synthetic-engine"]),
            patch.object(mcp_server.subprocess, "Popen", side_effect=OSError("test launch failure")) as launch,
        ):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "test launch failure"):
                    mcp_server.refine_live_scan(take.name)
                self.assertEqual(mcp_server.refine_status(take.name)["state"], "error")
        self.assertEqual(launch.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
