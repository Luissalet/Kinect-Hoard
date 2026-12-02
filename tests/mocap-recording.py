"""Regression test for a partial launch of motion recorders."""
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mocap


class MotionRecordingTests(unittest.TestCase):
    def test_second_launch_failure_releases_first_recorder(self):
        recorder = Mock(stderr=BytesIO())
        recorder.poll.return_value = None
        mode = {"input": "mjpeg"}
        with (
            patch.object(mocap, "_dshow_input", return_value=([], mode)),
            patch.object(mocap, "find_ffmpeg", return_value="synthetic-recorder"),
            patch.object(mocap.subprocess, "Popen", side_effect=[recorder, OSError("second recorder failed")]),
        ):
            with self.assertRaisesRegex(OSError, "second recorder failed"):
                mocap._record_ffmpeg(Path("."), [0, 1], 1, 30, 320, 240, Mock())
        recorder.kill.assert_called_once_with()
        recorder.wait.assert_called_once()
        self.assertTrue(recorder.stderr.closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
