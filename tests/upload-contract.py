"""Regression tests for publishing motion-capture uploads."""
import asyncio
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect, Request

import hoard_server


class MotionUploadTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.root = Path(temp)
        self.enterContext(patch.object(hoard_server.toolkit, "CAPTURE_DIR", self.root))
        self.enterContext(patch.object(hoard_server, "MAX_MOCAP_UPLOAD_BYTES", 4, create=True))
        self.folder = self.root / "mocap-fixture" / "videos"
        self.folder.mkdir(parents=True)
        self.previous = self.folder / "cam0.avi"
        self.previous.write_bytes(b"old")
        self.client = TestClient(hoard_server.app)
        self.params = {"filename": "new.mp4", "take": "mocap-fixture"}

    def assert_previous_video(self):
        self.assertEqual(list(self.folder.iterdir()), [self.previous])
        self.assertEqual(self.previous.read_bytes(), b"old")

    def test_limit_applies_to_streamed_body(self):
        def chunks():
            yield b"123"
            yield b"45"

        response = self.client.post("/api/mocap/upload", params=self.params, content=chunks())
        self.assertEqual(response.status_code, 413)
        self.assert_previous_video()

    def test_empty_upload_preserves_previous_video(self):
        response = self.client.post("/api/mocap/upload", params=self.params, content=b"")
        self.assertEqual(response.status_code, 400)
        self.assert_previous_video()

    def test_disconnected_upload_preserves_previous_video(self):
        messages = iter([
            {"type": "http.request", "body": b"12", "more_body": True},
            {"type": "http.disconnect"},
        ])

        async def receive():
            return next(messages)

        request = Request({"type": "http", "headers": []}, receive)
        with self.assertRaises(ClientDisconnect):
            asyncio.run(hoard_server.mocap_upload(request, **self.params))
        self.assert_previous_video()

    def test_complete_upload_replaces_previous_video(self):
        response = self.client.post("/api/mocap/upload", params=self.params, content=b"1234")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["bytes"], 4)
        new_file = self.folder / "cam0.mp4"
        self.assertEqual(list(self.folder.iterdir()), [new_file])
        self.assertEqual(new_file.read_bytes(), b"1234")


if __name__ == "__main__":
    unittest.main(verbosity=2)
