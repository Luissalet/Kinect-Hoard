"""Regression test for the published capture modification timestamp."""
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_server


class ArtifactTimestampTests(unittest.TestCase):
    def test_modification_time_has_an_explicit_offset(self):
        expected = datetime(2026, 7, 1, 12, 30, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            captures = Path(directory)
            capture = captures / "synthetic.txt"
            capture.write_bytes(b"fixture")
            os.utime(capture, (expected.timestamp(), expected.timestamp()))
            with patch.object(mcp_server, "CAPTURE_DIR", captures):
                item, = mcp_server.list_artifacts()
        self.assertEqual(item["filename"], capture.name)
        self.assertEqual(datetime.fromisoformat(item["modified"]), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
