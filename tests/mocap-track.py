"""Exercise tracking on processed points without opening any sensor."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters
import hoard_server
import mcp_server


def sample(folder):
    folder.mkdir()
    wrist = [None, [0, 1, 0], [.3, 1.4, 0], None, None, [-.5, 1, 0], [-.5, 1, .2], None]
    data = {"joints": ["left_wrist", "right_wrist", "nose"], "units": "metros", "fps": 4, "frames": len(wrist),
            "times": [i / 4 for i in range(len(wrist))],
            "positions": [[p, None, [0, 1.6, 0]] for p in wrist]}
    (folder / "skeleton.json").write_text(json.dumps(data), encoding="utf-8")
    return data


async def test_contract(root):
    take = "mocap-example"
    folder = root / take
    data = sample(folder)
    args = {"joint": "left_wrist", "take": take, "frame": 4}
    with patch.object(mcp_server, "CAPTURE_DIR", root), TestClient(hoard_server.app) as web:
        route = "/api/mocap/track"
        out = web.get(route, params=args).json()
        assert out["position_m"] is None and out["time_s"] == 1
        assert out["valid_frames"] == 4 and out["coverage"] == .5
        assert out["distance_m"] == .7  # no bridge from frame 2 to frame 5
        assert [(g["first"], g["last"], g["resume"]) for g in out["gaps"]] == [(0, 0, 1), (3, 4, 5), (7, 7, None)]
        assert out["gaps"][1]["resume_s"] == 1.25
        assert mcp_server.mocap_track("left_wrist", take, 2)["position_m"] == [.3, 1.4, 0]
        assert mcp_server.mocap_track("right_wrist", take)["distance_m"] is None
        assert mcp_server.mocap_track("nose", take)["distance_m"] == 0
        for wrong in ({"joint": "absent"}, {"frame": -1}, {"frame": 8}, {"take": "../bad"}):
            assert web.get(route, params={**args, **wrong}).status_code == 400
        assert web.get(route, params={**args, "take": "mocap-unknown"}).status_code == 404

        launcher = ("import mcp_server as s,sys; from pathlib import Path; "
                    "s.CAPTURE_DIR=Path(sys.argv[1]); s.mcp.run()")
        async with Client(StdioServerParameters(command=sys.executable, args=["-c", launcher, str(root)],
                                               cwd=str(Path(__file__).resolve().parents[1]))) as client:
            response = await client.call_tool("mocap_track", args)
            assert not response.is_error, response
            assert json.loads(response.content[0].text) == out
        for key, bad in [("times", [0] * len(data["times"])), ("units", "cm"), ("positions", [None]*8)]:
            (folder / "skeleton.json").write_text(json.dumps({**data, key: bad}), encoding="utf-8")
            assert web.get(route, params=args).status_code == 400


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        asyncio.run(test_contract(Path(work)))
    print("Joint trajectory, gaps, validation, HTTP and stdio MCP passed")
