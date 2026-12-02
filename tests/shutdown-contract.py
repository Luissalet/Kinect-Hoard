"""Regression tests for independent scanner and camera teardown."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hoard_server


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(hoard_server, "owned_engine", True))
        self.enterContext(patch.object(hoard_server, "owned_camera", True))
        toolkit = hoard_server.toolkit
        self.enterContext(patch.object(toolkit, "live_scan_status", return_value={"state": "ready"}))
        self.scanner_close = self.enterContext(patch.object(toolkit, "control_live_scan"))
        self.camera_close = self.enterContext(patch.object(toolkit, "close_camera"))

    def test_camera_is_closed_even_if_scanner_close_fails(self):
        self.scanner_close.side_effect = OSError("test scanner shutdown failure")

        async def lifespan():
            async with hoard_server.lifespan(hoard_server.app):
                pass

        with self.assertRaisesRegex(OSError, "test scanner shutdown failure"):
            asyncio.run(lifespan())
        self.scanner_close.assert_called_once_with("close")
        self.camera_close.assert_called_once_with()
        self.assertFalse(hoard_server.owned_engine)
        self.assertFalse(hoard_server.owned_camera)

    def test_both_resources_are_closed_on_lifespan_error(self):
        async def lifespan():
            async with hoard_server.lifespan(hoard_server.app):
                raise ValueError("test lifespan failure")

        with self.assertRaisesRegex(ValueError, "test lifespan failure"):
            asyncio.run(lifespan())
        self.scanner_close.assert_called_once_with("close")
        self.camera_close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main(verbosity=2)
