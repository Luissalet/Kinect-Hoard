"""Regression tests for the workspace copilot's destination lookup."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hoard_server


class CopilotContractTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        data = self.enterContext(TemporaryDirectory())
        hoard_server.install_copilot(self.app, "kinect-hoard", data,
                                     faustus_urls=["http://127.0.0.1:9"], token="synthetic")

    def test_info_returns_without_discovering_the_destination(self):
        upstream = AsyncMock(side_effect=httpx.ConnectError("synthetic unavailable destination"))
        with (
            patch.object(httpx.AsyncClient, "get", upstream),
            patch("urllib.request.build_opener") as opener,
            TestClient(self.app) as client,
        ):
            response = client.get("/api/copilot/info")

        opener.assert_not_called()
        upstream.assert_not_awaited()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["destination"], "unknown")
        self.assertIsNone(response.json()["settings_url"])

    def test_explicit_recheck_publishes_the_discovered_destination(self):
        upstream = AsyncMock(return_value=httpx.Response(200, json={"contract_version": 1}))
        with (
            patch.object(httpx.AsyncClient, "get", upstream),
            patch("urllib.request.build_opener") as opener,
            TestClient(self.app) as client,
        ):
            opener.return_value.open.side_effect = OSError("synthetic offline placement")
            checked = client.get("/api/copilot/info", params={"recheck": 1})
            cached = client.get("/api/copilot/info")
            launcher = client.get("/api/copilot/launcher.js")

        self.assertEqual(checked.status_code, 200)
        self.assertIn(checked.json()["destination"], {"pc", "remote"})
        self.assertTrue(checked.json()["settings_url"].endswith("/studio/settings"))
        self.assertEqual(cached.json(), checked.json())
        self.assertEqual(upstream.await_count, 1)
        self.assertEqual(launcher.status_code, 200)
        self.assertIn("/api/copilot/info?recheck=1", launcher.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
