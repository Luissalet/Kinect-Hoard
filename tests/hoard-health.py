"""The HTTP health probes stay passive with existing agent credentials."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with TemporaryDirectory() as directory, patch.dict("os.environ", {"KINECT_HOARD_DATA_DIR": directory}):
    token = "synthetic-token-length24"
    assert len(token) == 24
    token_file = Path(directory) / "mcp-token"
    token_file.write_text(token, encoding="utf-8")

    import hoard_server

    headers = {"Authorization": f"Bearer {token}"}
    manifest = json.loads((hoard_server.ROOT / "faustus-plugin.json").read_text(encoding="utf-8"))
    name = manifest["x-family"]["link_check"]["health_tool"]
    expected = {"ok": True, "app": "kinect-hoard", "status": "ready"}

    with TestClient(hoard_server.app) as client, patch.object(
        hoard_server.toolkit, "live_scan_status", side_effect=AssertionError("Health probed scanner")
    ), patch.object(
        hoard_server.toolkit, "camera_status", side_effect=AssertionError("Health probed camera")
    ), patch.object(hoard_server.family, "record_call") as recorded:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["service"] == "kinect-hoard"
        assert response.json()["camera_on_demand"] is True
        tools = client.get("/api/agent/tools").json()["tools"]
        assert len(tools) == len(hoard_server.tool_functions)
        assert f"{len(tools)} herramientas MCP y API compartidas." in manifest["notes"]
        assert {t["name"] for t in tools} >= {
            "list_modes", "start_camera", "connect_blender", "get_live_frame", "replay_session"
        }
        probe = next(row for row in tools if row["name"] == name)
        assert probe["annotations"]["readOnlyHint"] is True
        assert not probe["inputSchema"].get("required")
        assert token_file.read_text(encoding="utf-8") == token

        ordinary = client.post("/api/agent/call", headers=headers, json={
            "name": "list_capabilities", "arguments": {"generation": "one"},
        })
        assert ordinary.status_code == 200
        recorded.assert_called_once()
        recorded.reset_mock()

        for path, body in (
            ("/api/agent/call", {"name": name, "arguments": {}}),
            (f"/api/agent/{name}", {}),
        ):
            assert client.post(path, json=body).status_code == 401
            for suffix, history in (("", []), ("/", [307])):
                response = client.post(path + suffix, json=body, headers=headers)
                assert response.status_code == 200, (path + suffix, response.status_code)
                assert response.json() == expected
                assert [item.status_code for item in response.history] == history
        recorded.assert_not_called()

        # Rotation still works without restarting the HTTP app.
        from hoard_link.tokens import new_token

        rotated_token = new_token()
        token_file.write_text(rotated_token, encoding="utf-8")
        response = client.post("/api/agent/call", json={"name": name, "arguments": {}},
                               headers={"Authorization": f"Bearer {rotated_token}"})
        assert response.status_code == 200
        assert response.json() == expected
        recorded.assert_not_called()

    source = json.loads(hoard_server.toolkit.CATALOG.read_text(encoding="utf-8"))
    for generation in ("one", "360"):
        documented = source["capabilities"]
        listed = hoard_server.toolkit.list_capabilities(generation)
        assert [row["id"] for row in listed] == [row["id"] for row in documented]
        assert [row["status"] for row in listed] == [row[generation] for row in documented]

print("Legacy and rotated tokens work; normal and slash probe routes emit no audit events")
