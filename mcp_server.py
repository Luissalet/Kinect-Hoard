"""Local, stdio-only MCP access to Kinect Hoard's documented capabilities."""

from __future__ import annotations

import json
import math
import os
from functools import wraps
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
import camera_runtime as runtime
from workspace_catalog import catalog as mode_catalog


ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "docs" / "capabilities.json"
CAPTURE_DIR = ROOT / "captures"
mcp = MCPServer("Kinect Hoard")


def _catalog() -> dict[str, Any]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _exe() -> Path:
    candidates = (
        ROOT / "KinectHoard.App.exe",
        ROOT / "KinectHoard.App" / "bin" / "Release" / "net48" / "KinectHoard.App.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("KinectHoard.App.exe no está en el paquete; compila con build.ps1")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def kinect_link_status() -> dict[str, Any]:
    """Check the HTTP tool connection. Comprobar la conexión HTTP de herramientas."""
    return {"ok": True, "app": "kinect-hoard", "status": "ready"}


@mcp.tool()
def list_capabilities(generation: str = "one") -> list[dict[str, Any]]:
    """List documented Kinect capabilities and their real validation status for One or 360."""
    if generation not in ("one", "360"):
        raise ValueError("generation debe ser 'one' o '360'")
    return [
        {"id": item["id"], "title": item["title"], "status": item[generation], "output": item["output"]}
        for item in _catalog()["capabilities"]
    ]


@mcp.tool()
def get_capability(capability_id: str) -> dict[str, Any]:
    """Return status, data contract, source paths and adaptation notes for one capability."""
    item = next((x for x in _catalog()["capabilities"] if x["id"] == capability_id), None)
    if item is None:
        raise ValueError(f"Capacidad desconocida: {capability_id}")
    result = dict(item)
    result["documentation"] = (ROOT / item["docs"]).read_text(encoding="utf-8")
    return result


@mcp.tool()
def read_hoard_source(relative_path: str) -> str:
    """Read an allowlisted Hoard implementation or documentation file, for adapting it to another app."""
    catalog = _catalog()
    allowed = {"README.md", "PRIVACY.md", "THIRD_PARTY_NOTICES.md",
               "mcp_server.py", "faustus-plugin.json", "docs/capabilities.json"}
    allowed.update(f"docs/{path.name}" for path in (ROOT / "docs").glob("*.md"))
    for item in catalog["capabilities"]:
        allowed.update(item["code"])
        allowed.add(item["docs"])
    normalized = relative_path.replace("\\", "/")
    if normalized not in allowed:
        raise ValueError("Ruta fuera del catálogo de código y documentación")
    path = ROOT / normalized
    if not path.is_file():
        raise FileNotFoundError(normalized)
    content = path.read_text(encoding="utf-8")
    if len(content) > 80_000:
        return content[:80_000] + "\n[truncado: consulta el archivo local para más contexto]"
    return content


def _live_request(path: str = "status", action: bool = False) -> dict[str, Any]:
    return runtime.request("scanner", f"api/scan/{path}", action, timeout=.4 if path == "status" else 10)


@mcp.tool()
def start_live_scan(mode: str = "fixed", generation: str = "", subject: str = "person") -> dict[str, Any]:
    """Open the native live scanner. moving: handheld camera; fixed: subject moves before the camera.

    Defaults to 360 for moving and One for fixed. Both modes support person and
    object. Starts in preview; use control_live_scan('start') once positioned.
    """
    return _open_live_scan(mode, generation, subject, window=True)


def _open_live_scan(mode: str, generation: str, subject: str, window: bool) -> dict[str, Any]:
    with runtime.lifecycle():
        return _open_live_scan_locked(mode, generation, subject, window)


def _open_live_scan_locked(mode: str, generation: str, subject: str, window: bool) -> dict[str, Any]:
    if mode not in ("moving", "fixed") or subject not in ("person", "object"):
        raise ValueError("mode: moving/fixed; subject: person/object")
    generation = generation or ("360" if mode == "moving" else "one")
    if generation not in ("one", "360"):
        raise ValueError("generation: one/360")
    try:
        existing = _live_request()
    except OSError:
        existing = None
    if existing is not None and existing.get("replay"):
        # A replay holds the engine, not the sensor; a finished one gives way.
        if existing.get("state") not in ("finished", "error"):
            raise ValueError("Hay una reproducción en curso en el escáner; desconéctala antes de abrir la cámara")
        runtime.stop("scanner")
        existing = None
    if existing is not None:
        if (existing["mode"], existing["model"], existing["target"]) != (mode, generation, subject):
            raise ValueError("Hay otro escáner abierto; finaliza y cierra esa toma antes de cambiar de modo")
        return existing
    runtime.stop("camera")
    return runtime.launch("scanner", lambda port: [sys.executable, str(ROOT / "scanner_worker.py"),
                          mode, generation, subject, "window" if window else "headless", str(port)],
                          "api/scan/status", _exe())


@mcp.tool()
def live_scan_status() -> dict[str, Any]:
    """Read native scanner mode, camera, live tracking, export paths and actual limitations."""
    try:
        return _live_request()
    except urllib.error.URLError:
        return {"state": "closed", "detail": "Escáner cerrado. Ábrelo cuando vayas a utilizarlo."}


@mcp.tool()
def control_live_scan(action: str, x: float = 0, y: float = 0) -> dict[str, Any]:
    """Control start/pause/finish/close, select (normalized image x/y), orbit (radian deltas), or follow.

    finish exports the native mesh and an OBJ/MTL/PNG atlas from original RGB.
    Poll live_scan_status until finished; an accepted command is not a completed export.
    """
    if action not in ("start", "pause", "finish", "select", "orbit", "follow", "close"):
        raise ValueError("Acción de escáner desconocida")
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("Coordenadas no finitas")
    return _live_request(f"{action}?x={x}&y={y}", True)


TAKE_PREFIXES = ("live-", "synthetic-")


def _take_folders() -> list[Path]:
    """Saved takes with archived frames: live-* from the scanner, synthetic-* with ground truth."""
    folders = [p for prefix in TAKE_PREFIXES for p in CAPTURE_DIR.glob(prefix + "*")
               if (p / "live.scan.json").is_file() and (p / "session.khr").is_file()]
    return sorted(folders, key=lambda p: (p.name.startswith("live-"), p.name), reverse=True)


def _live_capture(capture: str) -> Path:
    """Resolve a captures/live-* (or synthetic-*) folder by name; empty means the newest live take."""
    if not capture:
        folders = [p for p in _take_folders() if p.name.startswith("live-")] or _take_folders()
        if not folders:
            raise FileNotFoundError("No hay tomas del escáner en directo con fotogramas archivados")
        return folders[0]
    if Path(capture).name != capture or not capture.startswith(TAKE_PREFIXES):
        raise ValueError("Indica el nombre de una carpeta live-* o synthetic-* de captures/")
    folder = CAPTURE_DIR / capture
    if not (folder / "live.scan.json").is_file() or not (folder / "session.khr").is_file():
        raise FileNotFoundError("La toma no conserva session.khr y live.scan.json")
    return folder


def _refine_summary(folder: Path) -> dict[str, Any]:
    refined = folder / "refined"
    result: dict[str, Any] = {"capture": folder.name, "state": "not_started"}
    progress = refined / "progress.json"
    if progress.is_file():
        try:
            result.update(json.loads(progress.read_text(encoding="utf-8")))
        except ValueError:
            result["state"] = "running"
    job = refined / "job.json"
    if result["state"] == "running" and job.is_file():
        pid = json.loads(job.read_text(encoding="utf-8")).get("pid")
        alive = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                               creationflags=subprocess.CREATE_NO_WINDOW).stdout
        if str(pid) not in alive:
            result.update(state="error", detail="El proceso de refinado terminó sin informe; consulta refined/refine.log")
    report = refined / "refine.json"
    if result["state"] == "finished" and report.is_file():
        data = json.loads(report.read_text(encoding="utf-8"))
        metrics = data["metrics"]
        result.update({
            "frames": data["frames"], "subject_frames": data["subject_frames"],
            "tracked_frames": len(data["poses"]), "relocalised": data["relocalised"], "lost": data["lost"],
            "loop_edges": data["loop_edges"], "turn_coverage": metrics["refined"].get("turn_coverage"),
            "nonrigid_pixels_removed_median": data["nonrigid_pixels_removed_median"],
            "native": metrics["native"], "odometry_only": metrics["odometry_only"], "refined": metrics["refined"],
            "files": {name: f"/api/workspace/file/{folder.name}/refined/{name}"
                      for name in ("refined.obj", "refined.mtl", "refined-albedo.png", "refined.ply", "refine.json")
                      if (refined / name).is_file()},
            "seconds": data["seconds"]})
    return result


@mcp.tool()
def list_live_captures() -> list[dict[str, Any]]:
    """List saved takes with archived frames and their refinement state.

    live-* are live scanner takes; synthetic-* are generated turns with ground
    truth (tests/turn_synthetic.py), usable for refine and replay alike.
    """
    rows = []
    for folder in _take_folders():
        manifest = json.loads((folder / "live.scan.json").read_text(encoding="utf-8"))
        summary = _refine_summary(folder)
        rows.append({"capture": folder.name, "kind": "synthetic" if folder.name.startswith("synthetic-") else "live",
                     "ground_truth": (folder / "ground_truth.json").is_file(),
                     "model": manifest.get("model"), "mode": manifest.get("mode"),
                     "target": manifest.get("target"), "archived_frames": len(manifest.get("poses", [])),
                     "native_obj": (folder / "scan.obj").is_file(), "refine_state": summary["state"],
                     "refined_obj": (folder / "refined" / "refined.obj").is_file()})
    return rows


def _start_background_job(command: list[str], progress: Path, job: Path, log_path: Path) -> int:
    job.unlink(missing_ok=True)
    progress.write_text(json.dumps({"state": "running", "stage": "starting", "progress": 0}), encoding="utf-8")
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        progress.write_text(json.dumps({"state": "error", "detail": str(exc)}), encoding="utf-8")
        raise
    job.write_text(json.dumps({"pid": process.pid, "command": command}), encoding="utf-8")
    return process.pid


@mcp.tool()
def refine_live_scan(capture: str = "", texture: bool = True, radius_metres: float = 0.5) -> dict[str, Any]:
    """Refine a finished live turn scan offline, without the camera, and keep the native result.

    Masks the subject (floor, background, cylinder around its axis), tracks it
    with coarse-to-fine coloured ICP, closes loops after a full turn with a pose
    graph, removes per-frame pixels of moving limbs, fuses a TSDF and bakes an
    OBJ/MTL/PNG atlas into captures/<capture>/refined/. Empty capture = newest
    take. Runs in the background: poll refine_status for progress and the
    before/after metrics (native vs refined).
    """
    if not 0.2 <= radius_metres <= 1.5:
        raise ValueError("radius_metres debe estar entre 0,2 y 1,5")
    folder = _live_capture(capture)
    current = _refine_summary(folder)
    if current["state"] == "running":
        return current
    command = [*_scan_command(), "--refine-live", str(folder), "--radius", str(radius_metres)]
    if not texture:
        command.append("--no-texture")
    refined = folder / "refined"
    refined.mkdir(exist_ok=True)
    (refined / "refine.json").unlink(missing_ok=True)
    pid = _start_background_job(command, refined / "progress.json", refined / "job.json", refined / "refine.log")
    return {"capture": folder.name, "state": "running", "pid": pid}


@mcp.tool()
def refine_status(capture: str = "") -> dict[str, Any]:
    """Progress of refine_live_scan and, when finished, native vs refined metrics and download paths."""
    return _refine_summary(_live_capture(capture))


def _replay_folder(replay: str) -> Path:
    if not replay:
        folders = sorted((p for p in CAPTURE_DIR.glob("replay-*") if (p / "session.intrinsics.json").is_file()),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        if not folders:
            raise FileNotFoundError("Todavía no hay reproducciones como en directo")
        return folders[0]
    if Path(replay).name != replay or not replay.startswith("replay-"):
        raise ValueError("Indica el nombre de una carpeta replay-* de captures/")
    folder = CAPTURE_DIR / replay
    if not folder.is_dir():
        raise FileNotFoundError(replay)
    return folder


@mcp.tool()
def replay_live_capture(capture: str = "", tracker: str = "icp", speed: float = 1.0) -> dict[str, Any]:
    """Feed a saved take through the live scanner as if the sensor were streaming it, without a camera.

    The native engine reads captures/<capture>/session.khr at the pace of its
    own timestamps (speed 1; 0.25-4 scales it, 0 processes every frame at
    once) and drops frames when processing falls behind, as the sensor would.
    tracker: icp = coloured ICP on the masked subject with relocalisation and
    loop closure (current live tracker); sift = the earlier RGB-feature chain,
    for comparison. Watch it on the scanner page or poll live_scan_status; at
    the end it exports mesh and atlas into captures/replay-*/ and measures the
    replay (see replay_score). Empty capture = newest live take.
    """
    if tracker not in ("icp", "sift"):
        raise ValueError("tracker: icp o sift")
    if not (speed == 0 or 0.25 <= speed <= 4):
        raise ValueError("speed: 0 (sin pausa) o entre 0,25 y 4")
    folder = _live_capture(capture)
    with runtime.lifecycle():
        try:
            existing = _live_request()
        except OSError:
            existing = None
        if existing is not None:
            idle = existing.get("state") in ("finished", "error", "closed") or (
                existing.get("state") == "ready" and not existing.get("frames_integrated"))
            if not idle:
                raise ValueError("Hay una toma en curso en el escáner; finalízala o desconéctala antes de reproducir otra")
            runtime.stop("scanner")
        runtime.stop("camera")
        name = f"replay-{datetime.now():%Y%m%d-%H%M%S}-{folder.name}"
        result = runtime.launch("scanner", lambda port: [sys.executable, str(ROOT / "scanner_worker.py"), "replay",
                                str(folder / "session.khr"), tracker, repr(float(speed)), str(port), str(CAPTURE_DIR / name)],
                                "api/scan/status", _exe())
    return {**result, "replay": name, "capture": folder.name, "tracker": tracker, "speed": speed}


def _replay_row(folder: Path) -> dict[str, Any]:
    row: dict[str, Any] = {"replay": folder.name, "state": "running"}
    journal, score = folder / "live.scan.json", folder / "replay-score.json"
    if journal.is_file():
        manifest = json.loads(journal.read_text(encoding="utf-8"))
        row.update(state="exported", source=Path(manifest.get("replay_source") or "").name,
                   tracker=manifest.get("tracker"), interrupted=bool(manifest.get("interrupted")),
                   latency=manifest.get("latency"), tracking=manifest.get("tracking"))
    if score.is_file():
        data = json.loads(score.read_text(encoding="utf-8"))
        row["state"] = "scored"
        row.update({k: data.get(k) for k in ("synthetic", "control_pairs", "reference_mesh", "mesh", "frames_tracked",
                                             "frames_archived", "subject_frames", "tracked_without_subject", "replay_feed")})
    elif (folder / "score.log").is_file() and journal.is_file():
        row["score_log"] = (folder / "score.log").read_text(encoding="utf-8", errors="replace")[-1500:]
    row["files"] = {name: f"/api/workspace/file/{folder.name}/{name}"
                    for name in ("scan.obj", "scan.mtl", "scan-albedo.png", "scan.ply", "live.scan.json", "replay-score.json")
                    if (folder / name).is_file()}
    return row


@mcp.tool()
def list_live_replays() -> list[dict[str, Any]]:
    """List replays as in live (captures/replay-*), newest first, with source take, tracker and scoring state."""
    folders = sorted(CAPTURE_DIR.glob("replay-*"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{k: v for k, v in _replay_row(f).items() if k in ("replay", "state", "source", "tracker", "interrupted")}
            for f in folders if f.is_dir()]


@mcp.tool()
def replay_score(replay: str = "") -> dict[str, Any]:
    """Measurements of a live replay (newest when empty).

    Tracking counts (tracked, relocalised, lost, loop closures, volume
    rebuilds), per-frame latency against the 30 fps budget (only frames that
    reached tracking; frames without the subject are counted as idle_frames;
    p95/p99 and the per-frame rebuild and surface-render cost), frames dropped
    and delivery delay of the replay, rotation error against ground truth
    (synthetic takes) for the final poses and for the poses each view was
    fused with (trajectory_live), pose error and overlap on the
    offline refine's held-out control pairs next to the recorded live and the
    refined poses (recorded takes), and the live mesh's depth residual.
    """
    return _replay_row(_replay_folder(replay))


@mcp.tool()
def open_studio() -> dict[str, Any]:
    """Open the Kinect studio: camera streams, recording, face, audio, gestures and geometry."""
    if live_scan_status()["state"] != "closed":
        raise ValueError("Desconecta el escáner antes de abrir el estudio para liberar la cámara")
    process = subprocess.Popen([str(_exe())], cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)
    return {"process_id": process.pid, "opened": True}


@mcp.tool()
def list_modes() -> list[dict[str, Any]]:
    """List every studio mode, executable recipe, tools, source and Toolkit sample references."""
    return mode_catalog(_catalog()["capabilities"])


@mcp.tool()
def start_camera(stream: str = "Color", generation: str = "one") -> dict[str, Any]:
    """Start or switch a live camera stream; camera/Blender/OBS share this reader. Never starts on catalogue access."""
    allowed = {"Color", "Depth", "Infrared", "LongExposureInfrared", "BodyIndex", "Skeleton", "BackgroundRemoved", "ColorDepth"}
    if generation not in ("one", "360") or stream not in allowed:
        raise ValueError("Sensor o flujo desconocido")
    if generation == "360" and stream not in {"Color", "Depth", "Infrared", "ColorDepth"}:
        raise ValueError("El backend libfreenect de 360 ofrece RGB, profundidad e IR. El cuerpo usa One.")
    with runtime.lifecycle():
        try:
            current = runtime.request("camera", "api/health", timeout=.3)
            if current.get("service") == "kinect-hoard-camera" and (current["sensor"], current["stream"]) == (generation, stream):
                return current
        except OSError:
            pass
        scan = live_scan_status()
        if scan["state"] not in ("closed", "ready", "connecting", "finished", "error"):
            raise ValueError("Hay un escaneo en curso. Páusalo, finaliza y desconecta antes de cambiar de modo.")
        runtime.stop("scanner")
        runtime.stop("camera")
        return runtime.launch("camera", lambda port: [str(_exe()), "--webserver-model", generation, str(port), stream, "0"], "api/health", _exe(), seconds=12)


@mcp.tool()
def camera_status() -> dict[str, Any]:
    """Read actual reader state, frame count, USB state and last error without opening a sensor."""
    try:
        result = runtime.request("camera", "api/health", timeout=.3)
        return result if result.get("service") == "kinect-hoard-camera" else {"streaming": False, "state": "closed"}
    except OSError:
        return {"streaming": False, "state": "closed"}


@mcp.tool()
def get_live_frame() -> dict[str, Any]:
    """Read live body joints in camera metres, depth pixel mapping, sequence and timestamp. Blender uses this contract."""
    return runtime.request("camera", "api/frame")


@mcp.tool()
def close_camera() -> dict[str, Any]:
    """Release the live stream and its sensor for another application."""
    with runtime.lifecycle():
        return runtime.stop("camera")


@mcp.tool()
def list_artifacts() -> list[dict[str, Any]]:
    """List saved captures, recordings, geometry and scan assets, newest first; never returns pixels."""
    if not CAPTURE_DIR.is_dir():
        return []
    extensions = {".khr", ".json", ".png", ".pgm", ".ply", ".obj", ".mtl", ".wav", ".txt"}
    paths = [p for p in CAPTURE_DIR.rglob("*") if p.is_file() and p.suffix.lower() in extensions]
    return [{"filename": p.relative_to(CAPTURE_DIR).as_posix(), "bytes": p.stat().st_size,
             "modified": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()} for p in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)]


@mcp.tool()
def open_demo(demo: str = "interaction") -> dict[str, Any]:
    """Open a working native interaction gallery, sound/beam monitor, dual camera view or avatar, directly in its mode."""
    if demo not in ("interaction", "audio", "dual", "avatar"):
        raise ValueError("demo: interaction/audio/dual/avatar")
    if live_scan_status()["state"] != "closed":
        raise ValueError("Finaliza y desconecta el escáner antes de abrir esta vista")
    close_camera()
    process = subprocess.Popen([str(_exe()), "--demo", demo], cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)
    return {"opened": True, "demo": demo, "process_id": process.pid}


@mcp.tool()
def replay_session(filename: str) -> dict[str, Any]:
    """Open a recorded KHR without a sensor, with pause/step/PNG/raw/gesture/avatar controls."""
    if Path(filename).name != filename or not filename.endswith(".khr") or not (CAPTURE_DIR / filename).is_file():
        raise ValueError("Indica un archivo KHR existente en captures/")
    process = subprocess.Popen([str(_exe()), "--replay-ui", str(CAPTURE_DIR / filename)], cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)
    return {"opened": True, "filename": filename, "process_id": process.pid}


@mcp.tool()
def connect_blender(launch: bool = True, hoard_url: str = "http://127.0.0.1:64321") -> dict[str, Any]:
    """Connect One skeleton to a live Blender armature; the Kinect panel can record animation keyframes."""
    current = camera_status()
    stream = current.get("stream") if current.get("sensor") == "one" and current.get("stream") in ("Skeleton", "ColorDepth") else "ColorDepth"
    reader = start_camera(stream, "one")
    script = ROOT / "integrations" / "blender_kinect.py"
    candidates = sorted(Path(os.environ.get("ProgramFiles", r"C:\Program Files")).glob("Blender Foundation/Blender */blender.exe"), reverse=True)
    result = {"reader": reader, "script_path": str(script), "endpoint": hoard_url.rstrip("/") + "/api/camera/frame", "launched": False}
    if launch:
        if not candidates:
            raise FileNotFoundError("No se encontró Blender instalado; descarga el script y ejecútalo desde el editor de Blender")
        runtime.DATA.mkdir(exist_ok=True)
        log = runtime.DATA / "blender.log"
        with log.open("w", encoding="utf-8") as output:
            process = subprocess.Popen([str(candidates[0]), "--python", str(script)], cwd=ROOT,
                                       stdout=output, stderr=subprocess.STDOUT,
                                       env={**os.environ, "KINECT_HOARD_URL": hoard_url}, creationflags=subprocess.CREATE_NO_WINDOW)
        result.update(launched=True, process_id=process.pid, log_path=str(log))
    return result


@mcp.tool()
def sensor_status() -> str:
    """Read current USB and Kinect backend status without starting a camera stream."""
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / "diagnose-mcp.txt"
    result = subprocess.run([str(_exe()), "--diagnose", str(path)], timeout=20, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(f"El diagnóstico terminó con código {result.returncode}")
    return path.read_text(encoding="utf-8")


def _camera_operation(function):
    @wraps(function)
    def run(*args, **kwargs):
        previous = camera_status()
        result = None
        try:
            with runtime.lifecycle():
                if live_scan_status()["state"] != "closed":
                    raise ValueError("Desconecta el escáner antes de esta captura para conservar la toma activa")
                runtime.stop("camera")
                result = function(*args, **kwargs)
        finally:
            if previous.get("streaming"):
                try:
                    start_camera(previous["stream"], previous["sensor"])
                except (OSError, RuntimeError):
                    if isinstance(result, dict):
                        result["preview_note"] = "La captura se guardó; vuelve a conectar la vista previa"
        return result
    return run


@mcp.tool()
@_camera_operation
def capture_artifact(kind: str, generation: str = "one") -> dict[str, Any]:
    """Capture one local artifact. Returns its path only; image or body contents are not sent to the model."""
    options = {
        "color": ("--capture", "Color", ".png"),
        "depth": ("--capture-raw", "Depth", ".pgm"),
        "infrared": ("--capture-raw", "Infrared", ".pgm"),
        "long_infrared": ("--capture-raw", "LongExposureInfrared", ".pgm"),
        "body_index": ("--capture-raw", "BodyIndex", ".pgm"),
        "skeleton_image": ("--capture", "Skeleton", ".png"),
        "background_removed": ("--capture", "BackgroundRemoved", ".png"),
        "registered_color": ("--capture", "ColorDepth", ".png"),
        "bodies": ("--bodies", "", ".json"),
        "point_cloud": ("--point-cloud", "", ".ply"),
        "mesh": ("--mesh", "", ".ply"),
        "color_cloud": ("--color-cloud", "", ".ply"),
        "color_mesh": ("--color-mesh", "", ".ply"),
    }
    if kind not in options:
        raise ValueError("kind debe ser uno de: " + ", ".join(options))
    if generation not in ("one", "360"):
        raise ValueError("generation debe ser 'one' o '360'")
    if generation == "360" and kind not in ("color", "depth", "infrared", "registered_color", "point_cloud", "mesh", "color_cloud", "color_mesh"):
        raise ValueError("La ruta nativa 360 admite RGB, profundidad, IR y geometría con o sin color")
    CAPTURE_DIR.mkdir(exist_ok=True)
    command, stream, suffix = options[kind]
    path = CAPTURE_DIR / f"{kind}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}{suffix}"
    if generation == "360":
        command += "-model"
        argv = [str(_exe()), command, generation, str(path)]
    else:
        argv = [str(_exe()), command, str(path)]
    if stream:
        argv.append(stream)
    result = subprocess.run(argv, timeout=35, capture_output=True)
    if result.returncode != 0 or not path.is_file():
        raise RuntimeError(f"La captura falló (código {result.returncode}); comprueba USB y que la cámara no esté ocupada")
    return {"kind": kind, "generation": generation, "path": str(path), "bytes": path.stat().st_size}


@mcp.tool()
@_camera_operation
def record_session(stream: str = "Depth", seconds: int = 10, generation: str = "one") -> dict[str, Any]:
    """Record up to 60 seconds at 5 fps in a local .khr file for offline debugging."""
    allowed = {"Color", "Depth", "Infrared", "LongExposureInfrared", "BodyIndex", "Skeleton", "BackgroundRemoved", "ColorDepth"}
    if stream not in allowed or not 1 <= seconds <= 60:
        raise ValueError("stream o seconds no válidos")
    if generation not in ("one", "360"):
        raise ValueError("generation debe ser 'one' o '360'")
    if generation == "360" and stream not in ("Color", "Depth", "Infrared"):
        raise ValueError("La ruta nativa 360 solo graba Color, Depth o Infrared")
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / f"session-{stream.lower()}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.khr"
    argv = [str(_exe()), "--record", str(path), str(seconds), stream] if generation == "one" else \
        [str(_exe()), "--record-model", generation, str(path), str(seconds), stream]
    result = subprocess.run(argv, timeout=seconds + 20, capture_output=True)
    if result.returncode != 0 or not path.is_file():
        raise RuntimeError(f"La grabación falló (código {result.returncode}); comprueba cámara y USB")
    metadata_path = path.with_suffix(".intrinsics.json")
    return {"path": str(path), "bytes": path.stat().st_size, "stream": stream, "generation": generation, "requested_seconds": seconds,
            "intrinsics_path": str(metadata_path) if metadata_path.is_file() else None}


@mcp.tool()
@_camera_operation
def record_audio(seconds: int = 10) -> dict[str, Any]:
    """Attempt Kinect One audio capture; report failure when the runtime produces no samples."""
    if not 1 <= seconds <= 60:
        raise ValueError("seconds debe estar entre 1 y 60")
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / f"audio-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.wav"
    result = subprocess.run([str(_exe()), "--audio-record", str(path), str(seconds)], timeout=seconds + 20, capture_output=True)
    metadata_path = path.with_suffix(".json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
    if metadata.get("audio_bytes", 0) == 0:
        raise RuntimeError("El runtime no entregó muestras de audio; consulta docs/audio.md y el estado del sensor")
    return {"path": str(path), "metadata_path": str(metadata_path), "bytes": path.stat().st_size,
            "complete": result.returncode == 0, "audio_seconds": metadata.get("audio_seconds"),
            "requested_seconds": seconds}


@mcp.tool()
@_camera_operation
def recognize_speech(seconds: int = 10) -> dict[str, Any]:
    """Record Kinect One audio locally and return recognized command events plus artifact paths."""
    if not 1 <= seconds <= 60:
        raise ValueError("seconds debe estar entre 1 y 60")
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / f"speech-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.wav"
    result = subprocess.run([str(_exe()), "--speech-live", str(path), str(seconds)], timeout=seconds + 35, capture_output=True)
    report_path = path.with_suffix(".speech.json")
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"La captura o el reconocimiento de voz falló (código {result.returncode})")
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    return {"audio_path": str(path), "report_path": str(report_path), "culture": report["culture"], "recognized": report["recognized"]}


@mcp.tool()
@_camera_operation
def analyze_face(generation: str = "one") -> dict[str, Any]:
    """Capture RGB from One or 360 and return frontal face rectangles and local artifact paths."""
    if generation not in ("one", "360"):
        raise ValueError("generation debe ser 'one' o '360'")
    CAPTURE_DIR.mkdir(exist_ok=True)
    prefix = f"face-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    report_path = CAPTURE_DIR / f"{prefix}.json"
    image_path = CAPTURE_DIR / f"{prefix}.png"
    if generation == "one":
        result = subprocess.run([str(_exe()), "--face-capture", str(report_path), str(image_path)], timeout=30, capture_output=True)
    else:
        source_path = CAPTURE_DIR / f"{prefix}-source.png"
        capture = subprocess.run([str(_exe()), "--capture-model", "360", str(source_path), "Color"], timeout=35, capture_output=True)
        if capture.returncode != 0 or not source_path.is_file():
            raise RuntimeError(f"La captura RGB 360 falló (código {capture.returncode})")
        result = subprocess.run([str(_exe()), "--face-image", str(source_path), str(report_path), str(image_path)], timeout=30, capture_output=True)
    if result.returncode != 0 or not report_path.is_file() or not image_path.is_file():
        raise RuntimeError(f"El análisis facial falló (código {result.returncode}); revisa el sensor y el modelo OpenCV")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"generation": generation, "report_path": str(report_path), "image_path": str(image_path), "width": report["width"], "height": report["height"], "faces": report["faces"]}


@mcp.tool()
@_camera_operation
def capture_face3d(seconds: int = 15) -> dict[str, Any]:
    """Capture a local Kinect One HD face mesh and report geometry metadata without returning facial data."""
    if not 1 <= seconds <= 60:
        raise ValueError("seconds debe estar entre 1 y 60")
    CAPTURE_DIR.mkdir(exist_ok=True)
    stem = f"face3d-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    report_path = CAPTURE_DIR / f"{stem}.json"
    mesh_path = CAPTURE_DIR / f"{stem}.ply"
    result = subprocess.run([str(_exe()), "--face3d", str(report_path), str(mesh_path), str(seconds)],
                            timeout=seconds + 20, capture_output=True)
    if result.returncode != 0 or not report_path.is_file() or not mesh_path.is_file():
        raise RuntimeError(f"La captura facial HD falló (código {result.returncode}); consulta el sensor y la visibilidad del rostro")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    face = report["face"]
    return {"report_path": str(report_path), "mesh_path": str(mesh_path),
            "frames_with_face": report["frames_with_face"], "alignment_quality": face["AlignmentQuality"],
            "vertices": len(face["VerticesMetres"]) // 3, "triangles": len(face["TriangleIndices"]) // 3}


@mcp.tool()
@_camera_operation
def scan_head(seconds: int = 90) -> dict[str, Any]:
    """Collect multiple face views to build a personalized local Kinect One HD face model."""
    if not 10 <= seconds <= 120:
        raise ValueError("seconds debe estar entre 10 y 120")
    CAPTURE_DIR.mkdir(exist_ok=True)
    stem = f"headscan-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    report_path = CAPTURE_DIR / f"{stem}.json"
    mesh_path = CAPTURE_DIR / f"{stem}.ply"
    result = subprocess.run([str(_exe()), "--headscan", str(report_path), str(mesh_path), str(seconds)],
                            timeout=seconds + 25, capture_output=True)
    if not report_path.is_file():
        raise RuntimeError(f"No se pudo iniciar el escaneo de cabeza (código {result.returncode})")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    face = report.get("face") or {}
    if result.returncode != 0 or not report.get("personalized_model") or not mesh_path.is_file():
        return {"complete": False, "report_path": str(report_path),
                "collection_status": face.get("ModelCollectionStatus"),
                "capture_status": face.get("ModelCaptureStatus"),
                "frames_with_face": report["frames_with_face"]}
    return {"complete": True, "report_path": str(report_path), "mesh_path": str(mesh_path),
            "frames_with_face": report["frames_with_face"],
            "vertices": len(face["VerticesMetres"]) // 3, "triangles": len(face["TriangleIndices"]) // 3}


@mcp.tool()
@_camera_operation
def capture_gestures(seconds: int = 10) -> dict[str, Any]:
    """Capture Kinect One skeleton frames and return local gesture events and a JSON report path."""
    if not 1 <= seconds <= 60:
        raise ValueError("seconds debe estar entre 1 y 60")
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / f"gestures-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    result = subprocess.run([str(_exe()), "--gestures-live", str(path), str(seconds)], timeout=seconds + 20, capture_output=True)
    if result.returncode != 0 or not path.is_file():
        raise RuntimeError(f"La captura de gestos falló (código {result.returncode})")
    report = json.loads(path.read_text(encoding="utf-8"))
    return {"report_path": str(path), "frames": report["frames"], "tracked_frames": report["tracked_frames"], "events": report["events"]}


@mcp.tool()
def analyze_gesture_session(filename: str) -> dict[str, Any]:
    """Analyze a Skeleton .khr file in captures/ and return its gesture events."""
    if Path(filename).name != filename or not filename.endswith(".khr"):
        raise ValueError("Indica solo el nombre de un archivo .khr de captures/")
    source = CAPTURE_DIR / filename
    if not source.is_file():
        raise FileNotFoundError(filename)
    output = CAPTURE_DIR / f"gestures-session-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    result = subprocess.run([str(_exe()), "--gestures-session", str(source), str(output)], timeout=30, capture_output=True)
    if result.returncode != 0 or not output.is_file():
        raise RuntimeError(f"No se pudo analizar la sesión de gestos (código {result.returncode})")
    report = json.loads(output.read_text(encoding="utf-8"))
    return {"report_path": str(output), "frames": report["frames"], "tracked_frames": report["tracked_frames"], "events": report["events"]}


def _scan_command() -> list[str]:
    bundled = ROOT / "KinectHoard.Fusion.exe"
    python = ROOT / ".venv-scan" / "Scripts" / "python.exe"
    if python.is_file() and (ROOT / "fusion.py").is_file():
        return [str(python), str(ROOT / "fusion.py")]
    if bundled.is_file():
        return [str(bundled)]
    raise RuntimeError("Falta Fusion: usa el ZIP completo o ejecuta setup-scan.ps1")


def _foreground_options(max_depth: float | None, roi: list[int] | None) -> list[str]:
    options: list[str] = []
    if max_depth is not None:
        if not 0.5 <= max_depth <= 4.5:
            raise ValueError("foreground_max_depth debe estar entre 0,5 y 4,5 m")
        options.extend(("--foreground-max-depth", str(max_depth)))
    if roi is not None:
        if len(roi) != 4 or any(not isinstance(value, int) or value < 0 for value in roi) or roi[2] == 0 or roi[3] == 0:
            raise ValueError("roi debe ser [x, y, ancho, alto] en píxeles de profundidad")
        options.extend(("--roi", *(str(value) for value in roi)))
    return options


@mcp.tool()
@_camera_operation
def scan_3d(seconds: int = 15, tracking: str = "auto", generation: str = "one",
            foreground_max_depth: float | None = None, roi: list[int] | None = None) -> dict[str, Any]:
    """Record synchronized RGBD from Kinect One or 360 and reconstruct a colored TSDF mesh locally."""
    if not 2 <= seconds <= 60 or tracking not in ("auto", "fixed") or generation not in ("one", "360"):
        raise ValueError("seconds debe estar entre 2 y 60, tracking auto/fixed y generation one/360")
    foreground_options = _foreground_options(foreground_max_depth, roi)
    CAPTURE_DIR.mkdir(exist_ok=True)
    stem = f"fusion-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    session = CAPTURE_DIR / f"{stem}.khr"
    mesh = CAPTURE_DIR / f"{stem}.ply"
    report_path = CAPTURE_DIR / f"{stem}.fusion.json"
    result = subprocess.run([*_scan_command(), str(session), str(mesh),
                             "--capture", str(seconds), "--model", generation, "--tracking", tracking, "--report", str(report_path),
                             *foreground_options],
                            timeout=seconds + 120, capture_output=True)
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"Fusion falló (código {result.returncode}): {result.stderr.decode(errors='replace')[-500:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"generation": generation, "session_path": str(session), "mesh_path": str(mesh), "report_path": str(report_path),
            "frames_integrated": report["frames_integrated"], "tracking_losses": report["tracking_losses"],
            "vertices": report["vertices"], "triangles": report["triangles"],
            "foreground_max_depth_metres": report["foreground_max_depth_metres"],
            "roi_depth_pixels": report["roi_depth_pixels"]}


@mcp.tool()
def fuse_session(filename: str, tracking: str = "auto",
                 foreground_max_depth: float | None = None, roi: list[int] | None = None) -> dict[str, Any]:
    """Reconstruct a colored TSDF mesh from a ColorDepth .khr file in captures/."""
    if Path(filename).name != filename or not filename.endswith(".khr") or tracking not in ("auto", "fixed"):
        raise ValueError("Indica el nombre de una sesión .khr en captures/ y tracking auto o fixed")
    foreground_options = _foreground_options(foreground_max_depth, roi)
    session = CAPTURE_DIR / filename
    if not session.is_file() or not session.with_suffix(".intrinsics.json").is_file():
        raise FileNotFoundError("Falta la sesión RGBD o su calibración")
    stem = f"fusion-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    mesh = CAPTURE_DIR / f"{stem}.ply"
    report_path = CAPTURE_DIR / f"{stem}.fusion.json"
    result = subprocess.run([*_scan_command(), str(session), str(mesh),
                             "--tracking", tracking, "--report", str(report_path), *foreground_options],
                            timeout=120, capture_output=True)
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"Fusion falló (código {result.returncode}): {result.stderr.decode(errors='replace')[-500:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"mesh_path": str(mesh), "report_path": str(report_path),
            "frames_integrated": report["frames_integrated"], "tracking_losses": report["tracking_losses"],
            "vertices": report["vertices"], "triangles": report["triangles"],
            "foreground_max_depth_metres": report["foreground_max_depth_metres"],
            "roi_depth_pixels": report["roi_depth_pixels"]}


@mcp.tool()
@_camera_operation
def scan_textured(seconds: int = 15, generation: str = "one", tracking: str = "auto",
                  texture_size: int = 2048, max_triangles: int = 100_000) -> dict[str, Any]:
    """Record One or 360 RGBD and export an OBJ, MTL, PNG atlas, PLY and quality report."""
    if not 2 <= seconds <= 60 or generation not in ("one", "360") or tracking not in ("auto", "fixed"):
        raise ValueError("seconds 2-60, generation one/360 y tracking auto/fixed")
    if texture_size not in (1024, 2048, 4096):
        raise ValueError("texture_size debe ser 1024, 2048 o 4096")
    if not 10_000 <= max_triangles <= 1_000_000:
        raise ValueError("max_triangles debe estar entre 10000 y 1000000")
    CAPTURE_DIR.mkdir(exist_ok=True)
    stem = f"textured-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    session = CAPTURE_DIR / f"{stem}.khr"
    obj = CAPTURE_DIR / f"{stem}.obj"
    report_path = CAPTURE_DIR / f"{stem}.scan.json"
    result = subprocess.run([*_scan_command(), "--quality", str(session), str(obj),
                             "--capture", str(seconds), "--model", generation,
                             "--tracking", tracking, "--texture-size", str(texture_size),
                             "--max-triangles", str(max_triangles),
                             "--report", str(report_path)], timeout=seconds + 600, capture_output=True)
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"Escáner falló (código {result.returncode}): {result.stderr.decode(errors='replace')[-700:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"generation": generation, "session_path": str(session), "obj_path": report["obj"],
            "texture_path": report["texture"], "ply_path": report["ply"], "report_path": str(report_path),
            "triangles": report["triangles"], "texture_observed_coverage": report["texture_observed_coverage"]}


@mcp.tool()
@_camera_operation
def scan_dual_textured(extrinsics_filename: str, seconds: int = 15,
                       texture_size: int = 2048, max_triangles: int = 100_000) -> dict[str, Any]:
    """Capture One and 360 concurrently and fuse a textured OBJ using measured extrinsics."""
    if Path(extrinsics_filename).name != extrinsics_filename or not extrinsics_filename.endswith(".json"):
        raise ValueError("Indica el nombre del JSON de calibración en captures/")
    if not 2 <= seconds <= 60 or texture_size not in (1024, 2048, 4096):
        raise ValueError("seconds 2-60 y texture_size 1024/2048/4096")
    if not 10_000 <= max_triangles <= 1_000_000:
        raise ValueError("max_triangles debe estar entre 10000 y 1000000")
    extrinsics = CAPTURE_DIR / extrinsics_filename
    if not extrinsics.is_file():
        raise FileNotFoundError(extrinsics_filename)
    stem = f"dual-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    one = CAPTURE_DIR / f"{stem}-one.khr"
    three_sixty = CAPTURE_DIR / f"{stem}-360.khr"
    obj = CAPTURE_DIR / f"{stem}.obj"
    report_path = CAPTURE_DIR / f"{stem}.scan.json"
    result = subprocess.run([*_scan_command(), "--quality", str(one), str(obj),
                             "--second-session", str(three_sixty), "--extrinsics", str(extrinsics),
                             "--capture-dual", str(seconds), "--tracking", "fixed",
                             "--texture-size", str(texture_size), "--max-triangles", str(max_triangles),
                             "--report", str(report_path)],
                            timeout=seconds + 600, capture_output=True)
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"Escaneo dual falló (código {result.returncode}): {result.stderr.decode(errors='replace')[-700:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"one_session_path": str(one), "360_session_path": str(three_sixty),
            "obj_path": report["obj"], "texture_path": report["texture"],
            "ply_path": report["ply"], "report_path": str(report_path),
            "triangles": report["triangles"], "texture_observed_coverage": report["texture_observed_coverage"],
            "capture_start_offset_seconds": report["capture_start_offset_seconds"],
            "capture_overlap_seconds": report["capture_overlap_seconds"]}


@mcp.tool()
def calibrate_dual_landmarks(first_points_metres: list[list[float]],
                             second_points_metres: list[list[float]],
                             threshold_metres: float = 0.02) -> dict[str, Any]:
    """Fit a rigid One <- 360 transform from corresponding measured XYZ landmarks."""
    if len(first_points_metres) != len(second_points_metres) or not 4 <= len(first_points_metres) <= 100:
        raise ValueError("Indica entre 4 y 100 pares de puntos XYZ")
    if any(len(point) != 3 for point in [*first_points_metres, *second_points_metres]):
        raise ValueError("Cada punto debe contener X, Y, Z en metros")
    if not 0.005 <= threshold_metres <= 0.05:
        raise ValueError("threshold_metres debe estar entre 0,005 y 0,05")
    CAPTURE_DIR.mkdir(exist_ok=True)
    stem = f"dual-calibration-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    landmarks = CAPTURE_DIR / f"{stem}-landmarks.json"
    output = CAPTURE_DIR / f"{stem}.json"
    landmarks.write_text(json.dumps({"format": "KINECT_HOARD_DUAL_LANDMARKS_1",
                                     "first_points_metres": first_points_metres,
                                     "second_points_metres": second_points_metres}), encoding="utf-8")
    result = subprocess.run([*_scan_command(), "--calibrate", str(landmarks), str(output),
                             "--threshold", str(threshold_metres)], timeout=30, capture_output=True)
    if result.returncode != 0 or not output.is_file():
        raise RuntimeError(f"Calibración falló: {result.stderr.decode(errors='replace')[-700:]}")
    calibration = json.loads(output.read_text(encoding="utf-8"))
    return {"calibration_filename": output.name, "calibration_path": str(output),
            "landmarks_path": str(landmarks), "rms_error_metres": calibration["rms_error_metres"],
            "inliers": calibration["inliers"], "landmarks": calibration["landmarks"],
            "world_from_second": calibration["world_from_second"]}


@mcp.tool()
def fuse_textured_sessions(first_filename: str, second_filename: str = "",
                           extrinsics_filename: str = "", tracking: str = "auto",
                           texture_size: int = 2048, max_triangles: int = 100_000) -> dict[str, Any]:
    """Texture one or two existing RGBD sessions in captures/; two need measured extrinsics JSON."""
    for filename in (first_filename, second_filename):
        if filename and (Path(filename).name != filename or not filename.endswith(".khr")):
            raise ValueError("Las sesiones deben ser nombres .khr de captures/")
    if not first_filename or tracking not in ("auto", "fixed") or texture_size not in (1024, 2048, 4096):
        raise ValueError("Indica primera sesión, tracking auto/fixed y tamaño de textura válido")
    if bool(second_filename) != bool(extrinsics_filename):
        raise ValueError("Una segunda sesión requiere calibración extrínseca medida")
    if not 10_000 <= max_triangles <= 1_000_000:
        raise ValueError("max_triangles debe estar entre 10000 y 1000000")
    if extrinsics_filename and (Path(extrinsics_filename).name != extrinsics_filename or not extrinsics_filename.endswith(".json")):
        raise ValueError("Indica solo el nombre del JSON de extrínsecos en captures/")
    sessions = [CAPTURE_DIR / first_filename] + ([CAPTURE_DIR / second_filename] if second_filename else [])
    if any(not path.is_file() or not path.with_suffix(".intrinsics.json").is_file() for path in sessions):
        raise FileNotFoundError("Falta una sesión RGBD o sus intrínsecos")
    extrinsics = CAPTURE_DIR / extrinsics_filename if extrinsics_filename else None
    if extrinsics is not None and not extrinsics.is_file():
        raise FileNotFoundError(extrinsics_filename)
    stem = f"textured-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    obj = CAPTURE_DIR / f"{stem}.obj"
    report_path = CAPTURE_DIR / f"{stem}.scan.json"
    command = [*_scan_command(), "--quality", str(sessions[0]), str(obj),
               "--tracking", tracking, "--texture-size", str(texture_size),
               "--max-triangles", str(max_triangles), "--report", str(report_path)]
    if extrinsics is not None:
        command.extend(("--second-session", str(sessions[1]), "--extrinsics", str(extrinsics)))
    result = subprocess.run(command, timeout=600, capture_output=True)
    if result.returncode != 0 or not report_path.is_file():
        raise RuntimeError(f"Escáner falló (código {result.returncode}): {result.stderr.decode(errors='replace')[-700:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {"obj_path": report["obj"], "texture_path": report["texture"],
            "ply_path": report["ply"], "report_path": str(report_path),
            "triangles": report["triangles"], "texture_observed_coverage": report["texture_observed_coverage"],
            "sessions": report["sessions"]}


@mcp.tool()
def session_info(filename: str) -> dict[str, Any]:
    """Summarize a locally recorded .khr session without returning any camera pixels."""
    if Path(filename).name != filename or not filename.endswith(".khr"):
        raise ValueError("Indica solo el nombre de un archivo .khr de captures/")
    source = CAPTURE_DIR / filename
    if not source.is_file():
        raise FileNotFoundError(filename)
    output = CAPTURE_DIR / f"session-info-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    try:
        result = subprocess.run([str(_exe()), "--session-info", str(source), str(output)], timeout=30, capture_output=True)
        if result.returncode != 0:
            raise RuntimeError(f"La sesión no se pudo leer (código {result.returncode})")
        return json.loads(output.read_text(encoding="utf-8"))
    finally:
        output.unlink(missing_ok=True)


MOCAP_PREFIX = "mocap-"
MOCAP_JOBS = {"record": "record-progress.json", "calibrate": "calibration-progress.json", "process": "progress.json"}
MOCAP_FILES = ("skeleton.json", "skeleton.csv", "motion.bvh", "motion.glb", "check.mp4", "report.json",
               "calibration.json")


def _mocap_command() -> list[str]:
    for python in (ROOT / ".venv-mocap" / "Scripts" / "python.exe", ROOT / ".venv-mocap" / "bin" / "python"):
        if python.is_file():
            return [str(python), str(ROOT / "mocap.py")]
    raise RuntimeError("Falta el entorno de captura de movimiento: ejecuta setup-mocap.ps1 una vez")


def _mocap_takes() -> list[Path]:
    folders = [p for p in CAPTURE_DIR.glob(MOCAP_PREFIX + "*") if p.is_dir()]
    return sorted(folders, key=lambda p: p.stat().st_mtime, reverse=True)


def _mocap_take(take: str, create: bool = False) -> Path:
    """captures/mocap-* by name; empty = newest (or a new one when create)."""
    if not take:
        if create:
            CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
            return Path(mkdtemp(prefix=f"{MOCAP_PREFIX}{datetime.now():%Y%m%d-%H%M%S}-", dir=CAPTURE_DIR))
        takes = _mocap_takes()
        if not takes:
            raise FileNotFoundError("Todavía no hay tomas de captura de movimiento")
        return takes[0]
    if Path(take).name != take or not take.startswith(MOCAP_PREFIX) or take in (".", ".."):
        raise ValueError("Indica el nombre de una carpeta mocap-* de captures/")
    folder = CAPTURE_DIR / take
    if not folder.is_dir():
        if not create:
            raise FileNotFoundError(take)
        folder.mkdir(parents=True)
    return folder


def _mocap_job_state(folder: Path, kind: str) -> dict[str, Any]:
    progress = folder / MOCAP_JOBS[kind]
    if not progress.is_file():
        return {"state": "not_started"}
    try:
        state = json.loads(progress.read_text(encoding="utf-8"))
    except ValueError:
        return {"state": "running"}
    job = folder / f"{kind}-job.json"
    if state.get("state") == "running" and job.is_file():
        pid = json.loads(job.read_text(encoding="utf-8")).get("pid")
        if os.name == "nt":
            alive = str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                                               text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        else:
            alive = Path(f"/proc/{pid}").exists()
        if not alive:
            log = folder / f"{kind}.log"
            tail = log.read_text(encoding="utf-8", errors="replace")[-600:] if log.is_file() else ""
            state.update(state="error", detail="El proceso terminó sin informe", log=tail)
    state.pop("updated", None)
    return state


def _mocap_start(folder: Path, kind: str, arguments: list[str]) -> dict[str, Any]:
    if any(_mocap_job_state(folder, other)["state"] == "running" for other in MOCAP_JOBS):
        raise ValueError("Esta toma ya tiene un trabajo en curso; espera a que termine")
    command = [*_mocap_command(), kind, str(folder), *arguments]
    pid = _start_background_job(command, folder / MOCAP_JOBS[kind], folder / f"{kind}-job.json", folder / f"{kind}.log")
    return {"take": folder.name, "job": kind, "state": "running", "pid": pid}


def _mocap_videos(folder: Path) -> list[str]:
    extensions = (".avi", ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".wmv")
    return sorted(p.name for p in folder.iterdir() if p.is_file() and p.suffix.lower() in extensions) \
        if folder.is_dir() else []


def _mocap_url(folder: Path, name: str) -> str:
    return f"/api/workspace/file/{folder.name}/{name}"


def _mocap_summary(folder: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"take": folder.name, "videos": _mocap_videos(folder / "videos"),
                              "calibration_videos": _mocap_videos(folder / "calib"),
                              "jobs": {kind: _mocap_job_state(folder, kind) for kind in MOCAP_JOBS}}
    calibration = folder / "calibration.json"
    if calibration.is_file():
        data = json.loads(calibration.read_text(encoding="utf-8"))
        result["calibration"] = {"method": data.get("method"), "cameras": len(data.get("cameras", [])),
                                 "reprojection_px": data.get("reprojection_rms_px", data.get("reprojection_px")),
                                 "copied_from": data.get("copied_from")}
    report = folder / "report.json"
    if report.is_file():
        data = json.loads(report.read_text(encoding="utf-8"))
        result["report"] = {k: data.get(k) for k in (
            "method", "cameras", "frames", "fps", "detector", "detection_rate", "ms_per_frame", "reprojection_px_median",
            "reprojection_px_p90", "core_points_valid", "gap_samples_filled", "filter", "cutoff_hz", "bvh", "glb",
            "check_video", "seconds", "intrinsics")}
    result["files"] = {name: _mocap_url(folder, name) for name in MOCAP_FILES if (folder / name).is_file()}
    return result


@mcp.tool()
def mocap_cameras() -> list[dict[str, Any]]:
    """List the webcams connected to this PC (index, name, resolution) for motion capture without Kinect.

    Opens each camera for a moment to check it delivers images; a camera in use by
    another program does not appear.
    """
    result = subprocess.run([*_mocap_command(), "cameras"], capture_output=True, text=True, timeout=90,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0:
        raise RuntimeError(f"No se pudieron listar las cámaras: {result.stderr[-400:]}")
    return json.loads(result.stdout.strip().splitlines()[-1])


@mcp.tool()
def mocap_snapshot(camera: int = 0) -> dict[str, Any]:
    """Save one JPEG from a webcam into captures/mocap-snapshots/ to check framing. Returns the path, not pixels."""
    if not 0 <= camera <= 9:
        raise ValueError("camera debe estar entre 0 y 9")
    folder = CAPTURE_DIR / "mocap-snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"camera{camera}-{datetime.now():%Y%m%d-%H%M%S-%f}.jpg"
    result = subprocess.run([*_mocap_command(), "snapshot", str(camera), str(path)], capture_output=True, text=True,
                            timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or not path.is_file():
        raise RuntimeError(f"La cámara {camera} no entregó imagen: {result.stderr[-300:]}")
    return {"camera": camera, "path": str(path), "url": f"/api/workspace/file/mocap-snapshots/{path.name}"}


@mcp.tool()
def mocap_board(squares_x: int = 5, squares_y: int = 7, square_mm: float = 35.0, marker_mm: float = 26.0) -> dict[str, Any]:
    """Generate a printable ChArUco board (A4 PDF at true scale) for calibrating 2-4 webcams.

    Print at 100 % and measure one square; pass the measured size to mocap_calibrate
    when it differs. The board's definition is saved beside the PDF.
    """
    folder = CAPTURE_DIR / "charuco"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"charuco-{squares_x}x{squares_y}-{square_mm:g}mm.pdf"
    result = subprocess.run([*_mocap_command(), "board", str(path), "--squares-x", str(squares_x), "--squares-y",
                             str(squares_y), "--square-mm", str(square_mm), "--marker-mm", str(marker_mm)],
                            capture_output=True, text=True, timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or not path.is_file():
        raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "No se pudo crear el PDF")
    return {"pdf": str(path), "url": f"/api/workspace/file/charuco/{path.name}",
            "board": {"squares_x": squares_x, "squares_y": squares_y, "square_mm": square_mm, "marker_mm": marker_mm,
                      "dictionary": "DICT_4X4_50"}}


@mcp.tool()
def mocap_record(cameras: list[int] = [0], seconds: float = 10, fps: int = 30, purpose: str = "motion",
                 take: str = "", width: int = 1280, height: int = 720) -> dict[str, Any]:
    """Record 1-4 webcams at once into a motion-capture take (captures/mocap-*), in the background.

    purpose motion records the movement (videos/); calibration records the ChArUco
    board (calib/). Every frame keeps a shared-clock timestamp for syncing. Empty
    take = new take. Poll mocap_status; then mocap_calibrate (2+ cameras) and
    mocap_process.
    """
    if not 1 <= len(cameras) <= 4 or len(set(cameras)) != len(cameras) or any(not 0 <= c <= 9 for c in cameras):
        raise ValueError("Elige entre 1 y 4 cámaras distintas (índices de mocap_cameras)")
    if not 1 <= seconds <= 120 or not 5 <= fps <= 60 or purpose not in ("motion", "calibration"):
        raise ValueError("seconds 1-120, fps 5-60 y purpose motion o calibration")
    if (width, height) not in ((640, 480), (1280, 720), (1920, 1080)):
        raise ValueError("Resolución: 640×480, 1280×720 o 1920×1080")
    folder = _mocap_take(take, create=True)
    return _mocap_start(folder, "record", ["--cameras", ",".join(map(str, cameras)), "--seconds", str(seconds),
                                           "--fps", str(fps), "--width", str(width), "--height", str(height),
                                           "--purpose", purpose])


@mcp.tool()
def mocap_calibrate(take: str = "", method: str = "charuco", square_mm: float = 0, marker_mm: float = 0,
                    subject_height_m: float = 1.70, fov_degrees: float = 60.0, from_take: str = "") -> dict[str, Any]:
    """Calibrate the cameras of a motion-capture take (background; poll mocap_status).

    charuco: the board videos in calib/ (or videos/) give each camera's lens and
    position; square_mm/marker_mm override the printed sizes (0 = board defaults).
    body: without a board, from the person's own landmarks in videos/ (focal from
    fov_degrees, metric scale from subject_height_m, about ±5 %). from_take: reuse
    another take's calibration when the cameras have not moved (immediate).
    """
    folder = _mocap_take(take)
    if from_take:
        source = _mocap_take(from_take) / "calibration.json"
        if not source.is_file():
            raise FileNotFoundError(f"{from_take} no tiene calibración")
        data = json.loads(source.read_text(encoding="utf-8"))
        data["copied_from"] = from_take
        (folder / "calibration.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return _mocap_summary(folder)
    if method not in ("charuco", "body"):
        raise ValueError("method: charuco o body")
    if not 1.0 <= subject_height_m <= 2.3 or not 30 <= fov_degrees <= 120:
        raise ValueError("subject_height_m 1,0-2,3 y fov_degrees 30-120")
    arguments = ["--method", method, "--height", str(subject_height_m), "--fov", str(fov_degrees)]
    if square_mm:
        arguments += ["--square-mm", str(square_mm)]
    if marker_mm:
        arguments += ["--marker-mm", str(marker_mm)]
    return _mocap_start(folder, "calibrate", arguments)


@mcp.tool()
def mocap_process(take: str = "", videos: list[str] = [], model: str = "full", smoothing: str = "butterworth",
                  cutoff_hz: float = 6.0, subject_height_m: float = 1.70, fov_degrees: float = 60.0,
                  auto_calibrate: bool = True, check_video: bool = True) -> dict[str, Any]:
    """Turn 1-4 videos of a person into a 3D skeleton, BVH, animated GLB and a check video (background).

    One video: monocular 3D pose (MediaPipe metric body, placed with the camera's
    field of view). Two to four: triangulation with the take's calibration; with
    none and auto_calibrate, it calibrates from the body first. Then gap filling
    and smoothing: Butterworth (cutoff_hz), Savitzky-Golay or none. videos: absolute
    paths of existing files to copy into a new take (camera order = list order);
    otherwise the take's videos/. model: lite, full or heavy. Poll mocap_status.
    """
    if model not in ("lite", "full", "heavy") or smoothing not in ("butterworth", "savgol", "none"):
        raise ValueError("model lite/full/heavy y smoothing butterworth/savgol/none")
    if not 1 <= cutoff_hz <= 15 or not 1.0 <= subject_height_m <= 2.3 or not 30 <= fov_degrees <= 120:
        raise ValueError("cutoff_hz 1-15, subject_height_m 1,0-2,3 y fov_degrees 30-120")
    if videos:
        if not 1 <= len(videos) <= 4:
            raise ValueError("Entre 1 y 4 vídeos")
        sources = [Path(v) for v in videos]
        for source in sources:
            if not source.is_absolute() or not source.is_file():
                raise FileNotFoundError(f"No existe el vídeo {source}")
        folder = _mocap_take(take, create=True)
        target = folder / "videos"
        if _mocap_videos(target):
            raise ValueError("La toma ya tiene vídeos; deja take vacío para crear una nueva")
        target.mkdir(exist_ok=True)
        import shutil
        for k, source in enumerate(sources):
            shutil.copy2(source, target / f"cam{k}{source.suffix.lower()}")
    else:
        folder = _mocap_take(take)
    if not _mocap_videos(folder / "videos"):
        raise FileNotFoundError("La toma no tiene vídeos; graba con mocap_record o sube vídeos")
    arguments = ["--model", model, "--filter", smoothing, "--cutoff", str(cutoff_hz), "--height", str(subject_height_m),
                 "--fov", str(fov_degrees)]
    if not auto_calibrate:
        arguments.append("--no-auto-calibrate")
    if not check_video:
        arguments.append("--no-video")
    return _mocap_start(folder, "process", arguments)


@mcp.tool()
def mocap_status(take: str = "") -> dict[str, Any]:
    """State of a motion-capture take: videos, recording/calibration/processing progress, results and file paths."""
    return _mocap_summary(_mocap_take(take))


@mcp.tool()
def mocap_track(joint: str, take: str = "", frame: int = 0) -> dict[str, Any]:
    """Follow a processed joint (e.g. left_wrist) in a take. Frames start at zero.
    Return its position at frame, length in metres over consecutive samples, coverage
    and gaps with recovery frames. Filtered samples may include filled detections.
    """
    folder = _mocap_take(take)
    path = folder / "skeleton.json"
    if not path.is_file():
        raise FileNotFoundError("Procesa la toma para consultar su esqueleto.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("units") != "metros":
        raise ValueError("Se necesita un esqueleto en metros.")
    names, positions, times = (data.get(key) for key in ("joints", "positions", "times"))
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names) or joint not in names:
        raise ValueError(f"Elige una articulación de la toma. Disponibles: {names}")
    if (not isinstance(positions, list) or not isinstance(times, list) or len(positions) != len(times)
            or len(times) != data.get("frames") or not 0 <= frame < len(times)):
        raise ValueError("Comprueba los fotogramas de la toma y el índice solicitado.")

    column = names.index(joint)
    valid = links = 0
    distance = 0.0
    previous = None
    gaps = []
    for i, (row, t) in enumerate(zip(positions, times)):
        if (type(t) not in (int, float) or not math.isfinite(t) or (i and t <= times[i-1])
                or not isinstance(row, list) or len(row) != len(names)):
            raise ValueError(f"Datos incoherentes en el fotograma {i}.")
        point = row[column]
        if point is None:
            if i == 0 or previous is not None:
                gaps.append({"first": i, "start_s": t, "resume": None, "resume_s": None})
            gaps[-1]["last"] = i
        else:
            if (not isinstance(point, list) or len(point) != 3
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)):
                raise ValueError(f"Coordenadas inválidas en el fotograma {i}.")
            if previous is not None:
                distance += math.dist(previous, point)
                links += 1
            elif gaps:
                gaps[-1].update(resume=i, resume_s=t)
            valid += 1
        previous = point
    return {"take": folder.name, "joint": joint, "frame": frame, "time_s": times[frame],
            "position_m": positions[frame][column], "frames": len(times), "valid_frames": valid,
            "coverage": valid / len(times), "distance_m": round(distance, 6) if links else None,
            "gaps": gaps, "source": "processed"}


@mcp.tool()
def mocap_list() -> list[dict[str, Any]]:
    """Motion-capture takes, newest first, with their videos, calibration and whether they are processed."""
    rows = []
    for folder in _mocap_takes():
        rows.append({"take": folder.name, "videos": len(_mocap_videos(folder / "videos")),
                     "calibration_videos": len(_mocap_videos(folder / "calib")),
                     "calibrated": (folder / "calibration.json").is_file(),
                     "processed": (folder / "motion.bvh").is_file(),
                     "state": next((s["state"] for s in (_mocap_job_state(folder, k) for k in MOCAP_JOBS)
                                    if s["state"] == "running"), "idle")})
    return rows


@mcp.tool()
def mocap_export(take: str = "", destination: str = "files", target_path: str = "", target_id: int = 0) -> dict[str, Any]:
    """Exports of a processed take: files (paths of JSON, CSV, BVH, GLB and check video), or send the animated GLB to
    Vulcan's Hoard: vulcan_fbx (FBX for Unity/Mixamo, verified by Blender) or vulcan_retarget (onto the rig in
    target_path or Vulcan library model target_id)."""
    folder = _mocap_take(take)
    glb = folder / "motion.glb"
    if not glb.is_file():
        raise FileNotFoundError("La toma no está procesada; usa mocap_process")
    files = {name: str(folder / name) for name in MOCAP_FILES if (folder / name).is_file()}
    if destination == "files":
        return {"take": folder.name, "files": files,
                "urls": {name: _mocap_url(folder, name) for name in files}}
    if destination not in ("vulcan_fbx", "vulcan_retarget"):
        raise ValueError("destination: files, vulcan_fbx o vulcan_retarget")
    from hoard_link import family
    if not family.status().get("app"):
        family.configure("kinect-hoard", str(ROOT / "data"))
    if destination == "vulcan_fbx":
        answer = family.call("vulcan", "anim_fbx_export", {"path": str(glb)}, timeout=900)
    else:
        if not target_path and not target_id:
            raise ValueError("Indica target_path (GLB/glTF/FBX con esqueleto) o target_id de la biblioteca de Vulcan")
        arguments: dict[str, Any] = {"source_path": str(glb)}
        if target_path:
            arguments["target_path"] = target_path
        else:
            arguments["target_id"] = target_id
        answer = family.call("vulcan", "anim_retarget", arguments, timeout=900)
    return {"take": folder.name, "destination": destination, "source": str(glb), "ok": answer.get("ok"),
            "vulcan": answer.get("result", answer.get("error"))}


@mcp.resource("kinect-hoard://capabilities")
def capabilities_resource() -> str:
    """Machine-readable capability catalog and validation status."""
    return CATALOG.read_text(encoding="utf-8")


SKILLS_DIR = CAPTURE_DIR / "skills"      # procedures from the family's skill library, copied here by the hub


def _skills() -> list[dict[str, Any]]:
    try:
        rows = json.loads((SKILLS_DIR / "index.json").read_text(encoding="utf-8")).get("skills", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("slug"), str)]


@mcp.tool()
def skills_list() -> list[dict[str, Any]]:
    """The skills this app carries: procedures from the family's skill library for the work done here. Read the one that fits with skill_read before starting."""
    return [{key: row.get(key) for key in ("slug", "name", "description", "version", "files")} for row in _skills()]


@mcp.tool()
def skill_read(slug: str) -> dict[str, Any]:
    """One of this app's skills in full: the procedure to follow, its pitfalls and how to verify the result."""
    wanted = slug.strip().lower().removeprefix("skill-")
    row = next((item for item in _skills() if item["slug"] == wanted), None)
    if row is None:
        raise ValueError(f"No hay ninguna skill llamada {wanted!r}; skills_list dice cuales hay")
    return {"slug": row["slug"], "name": row.get("name") or row["slug"], "version": row.get("version") or "",
            "text": (SKILLS_DIR / row["slug"] / "SKILL.md").read_text(encoding="utf-8")}


@mcp.resource("kinect-hoard://toolkit-map")
def toolkit_map_resource() -> str:
    """Mapping from the original Kinect Developer Toolkit examples to Hoard."""
    return (ROOT / "docs" / "toolkit-map.md").read_text(encoding="utf-8")


if __name__ == "__main__":
    mcp.run()
