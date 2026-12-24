# Kinect Hoard

*Versión en español: [README.md](README.md).*

A local studio for exploring, recording and reusing Kinect One and Kinect 360 features through a shared camera API.

![Kinect Hoard icon](app-icon.png)

## Overview

Kinect Hoard detects both Kinect models and opens them on demand. The web and desktop studios, command line and MCP tools provide access to camera streams, body tracking, 3D scanning, face tracking, audio and gestures. The capability catalog links to the source code and examples for reuse in other applications.

The web studio also captures motion from webcams or saved videos without a Kinect.

## Features

**Camera**
- RGB, depth, infrared and color registered to depth on One and on the native 360 backend. Long-exposure infrared, body index and background removal are One features.
- Simultaneous desktop preview of both sensors, with independent reconnection.
- Automatic stream recovery when Windows detects the sensor again after a USB interruption.
- Clean output at `/camera-output` for use as a browser source in OBS.

**Body, avatar and gestures**
- One skeleton tracking, a 2D avatar, camera and depth coordinates, and background removal.
- Gesture engine and desktop demos with hand-controlled ShapeGame and TicTacToe.
- Live joint data for an armature in Blender, with animation keyframe recording.

**3D scanner**
- The live scanner at `/scanner` starts with **Kinect One**, **Cámara fija** (fixed camera) and **Persona** (person) selected. The body mask isolates the subject as the colored surface grows. Color ICP against keyframes supports relocalization, rejection of moving arms and pose-graph loop closure.
- **Finalizar y texturizar** saves the live scan as OBJ, MTL, PNG texture atlas and PLY.
- **Reproducir como en directo** feeds a saved take, including synthetic takes, through the live engine and measures the result. The scanner can replay at the recorded pace, at another speed or without pauses.
- **Refinar giro** reprocesses a saved take without opening a camera. It saves `refined.ply` and a report comparing the native and refined results. With texturing enabled, it also exports `refined.obj`, MTL and a PNG atlas.
- Short textured scans in Fusion (`--quality`) export OBJ, MTL, PNG, PLY and a report.
- Fusion reconstructs RGBD sessions with a color TSDF and optional depth limit and region of interest.
- Dual One and 360 scanning requires a JSON file with measured extrinsics between the cameras. The `calibrate_dual_landmarks` tool can generate it from matching 3D points.
- Single-frame point clouds and PLY meshes, with optional color, and a desktop PLY and OBJ viewer.

**Face, audio and speech**
- Frontal 2D face detection on RGB frames. One also provides HD face tracking (landmarks, orientation and mesh) and 3D face capture. The custom face model tool reports which views it still needs.
- One WAV recording with beam direction metadata.
- Command recognition with the local Windows recognizer and an editable grammar (`speech-commands.txt`).

**Motion capture**
- At `/mocap`, record from one to four webcams or upload videos. With multiple views, calibrate using a ChArUco board or body landmarks, or reuse the calibration from another take with the same camera setup.
- Follow one joint in 3D, measure its path in metres and jump to a gap or the first recovered frame in the check video.
- Preview the animated skeleton and the check video, and download BVH, animated GLB, JSON and CSV. The connected export integration adds FBX conversion and retargeting to another rig.

**Sessions and tools**
- Record `.khr` sessions and play them back in the desktop studio without a sensor, with pause and frame-by-frame playback.
- The [desktop stream server](docs/webserver.md) uses `http://127.0.0.1:8765` when opened from the desktop menu. The OpenCV and MATLAB examples read RGB images and raw depth from this server.
- USB and audio diagnostics (`diagnose-usb.ps1`, `diagnose-audio.ps1`).

The [catalog](docs/capabilities.json) distinguishes verified, partial, stream-only, implemented but unverified, and planned capabilities by sensor.

## Running the app

The x64 desktop app requires Windows and .NET Framework 4.8. To build it, use a .NET SDK that can target .NET Framework 4.8. Kinect One needs Kinect Runtime 2.x. `install-one-runtime.ps1` downloads the Microsoft installer and checks its SHA-256. For the native 360 backend, `install-360-driver.ps1` guides setup of `libusbK` with Zadig for USB camera ID `045E:02AE`.

```powershell
.\build.ps1          # Build the executable and its camera modules
.\run.ps1            # Build and launch the desktop studio
```

- **Web studio:** run `setup-mcp.ps1` once with Python 3.11 or later and the shared family library (`HoardLink`) alongside the repository. Open **Kinect Hoard** from Hoard Hub or run `.\.venv\Scripts\python.exe .\hoard_server.py`. The server binds to `http://127.0.0.1:64321` and exposes `/api/health`. On the scanner page, **Conectar cámara** opens the preview and **Iniciar escaneo** starts integrating frames. The studio screens are in Spanish, or in English when the browser is set to another language (`ui/english.js` holds the English of each sentence).
- **Fusion scanner:** `setup-scan.ps1` prepares the Python 3.12 x64 environment. `build-scan.ps1` builds the `KinectHoard.Fusion.exe` bundle with its supporting files.
- **Motion capture:** run `setup-mocap.ps1` with Python 3.13 x64 to prepare the environment and download the pose models. Then open **Captura de movimiento** in the web studio. Set `KINECT_MOCAP_OPENCV_CAPTURE=1` to force OpenCV for webcam capture.
- **Desktop package:** `package.ps1` generates `KinectHoard-One.zip` (tracked with Git LFS) with the desktop executable, camera and face libraries, Fusion bundle, documentation, catalog and MCP files. Extract it on Windows x64, install the runtime or driver for the sensor, and open `KinectHoard.App.exe`. Use the source checkout for motion capture setup.
- **Command line**, from the directory containing the executable:

```powershell
.\KinectHoard.App.exe --capture capture.png Color          # Also Depth, Infrared, LongExposureInfrared, BodyIndex, Skeleton, BackgroundRemoved, ColorDepth
.\KinectHoard.App.exe --capture-raw depth.pgm Depth         # Original 16-bit values
.\KinectHoard.App.exe --bodies bodies.json
.\KinectHoard.App.exe --color-mesh mesh.ply                 # Also --point-cloud, --mesh or --color-cloud with an output path
.\KinectHoard.App.exe --record session.khr 10 Depth
.\KinectHoard.App.exe --replay-last session.khr last.png
.\KinectHoard.App.exe --stress-dual diagnostics 60 Color Depth
.\KinectHoard.App.exe --capture-model 360 capture-360.png Color
```

See [camera capture](docs/camera.md), [geometry](docs/geometry.md) and [sessions](docs/session.md) for command details.

## Connecting to Faustus and Hoard Hub

The `faustus-plugin.json` manifest (`kinect-hoard`) describes how Hoard Hub opens the studio on demand with the shared theme and access to Faustus. The home page offers eleven [modes](docs/workspace.md) and 26 catalog entries. Use `GET /api/workspace/modes` for the mode catalog or `GET /api/camera/frame` for live frame metadata and joints when the reader provides them.

`mcp_server.py` uses `stdio`. `setup-mcp.ps1` prepares its Python environment. `KINECT_HOARD_DIR` is the installation path placeholder in the manifest. Connecting or listing tools leaves the cameras closed. Image and audio capture tools return local paths. The HTTP server publishes the same tools through the shared `/api/agent/tools` and `/api/agent/call` contract.

| Group | Tools |
| --- | --- |
| Catalog and source | `list_capabilities`, `get_capability`, `read_hoard_source`, `list_modes`, `list_artifacts`, `open_studio`, `open_demo`, `sensor_status` |
| Camera | `start_camera`, `camera_status`, `get_live_frame`, `close_camera`, `capture_artifact` |
| Live scanner | `start_live_scan`, `live_scan_status`, `control_live_scan`, `list_live_captures`, `refine_live_scan`, `refine_status`, `replay_live_capture`, `list_live_replays`, `replay_score` |
| Reconstruction | `scan_3d`, `scan_head`, `fuse_session`, `scan_textured`, `scan_dual_textured`, `fuse_textured_sessions`, `calibrate_dual_landmarks` |
| Face, audio and gestures | `analyze_face`, `capture_face3d`, `record_audio`, `recognize_speech`, `capture_gestures`, `analyze_gesture_session` |
| Sessions and Blender | `record_session`, `replay_session`, `session_info`, `connect_blender` |
| Motion capture | `mocap_cameras`, `mocap_snapshot`, `mocap_board`, `mocap_record`, `mocap_calibrate`, `mocap_process`, `mocap_status`, `mocap_track`, `mocap_list`, `mocap_export` |
| Skills | `skills_list`, `skill_read` |

The manifest names `depth-camera-capture` and `web-3d-asset-pipeline`. Agents can list and read the skills made available by Hoard Hub. MCP also exposes `kinect-hoard://capabilities` and `kinect-hoard://toolkit-map`. See [MCP and Faustus](docs/mcp.md) for arguments and [studio modes](docs/workspace.md) for integrations.

## Repository layout

| Path | Contents |
| --- | --- |
| `KinectHoard.Core` | `ICameraBackend` interface, BGRA frame format and USB detection |
| `KinectHoard.Driver.One` | One backend using Kinect Runtime 2.x |
| `KinectHoard.Driver.ThreeSixty`, `KinectHoard.Driver.ThreeSixty.Native`, `KinectHoard.Native360` | Legacy SDK 1.8 backend and native libfreenect/libusb backend for 360 |
| `KinectHoard.App` | WinForms studio and CLI. Each camera backend runs in its own `AppDomain` |
| `hoard_server.py`, `ui/` | Local web server and studio |
| `mcp_server.py`, `faustus-plugin.json` | MCP server and integration manifest |
| `fusion.py`, `quality_scan.py`, `turn_refine.py`, `mocap.py` | Fusion, textured scanning, take refinement and motion capture |
| `docs/` | Capability guides and `capabilities.json` |
| `tests/` | Smoke and synthetic tests |
| `licenses/` | Third-party license texts |

## Development and tests

In the source checkout, `tests/` includes `smoke_mcp.py`, `workspace-contract.py`, `live-replay.py`, `turn-refine-smoke.py` and `mocap-smoke.py`. Use the Python environment for the feature under test. `build.ps1` builds the app and `build-native360.ps1` rebuilds the native 360 DLLs from pinned sources.

## Known limits

- For Kinect 360 on Windows 11, use the native backend for RGB, depth, infrared and RGBD. The optional legacy SDK 1.8 backend is the only one with 360 skeleton tracking. See the [360 driver guide](docs/driver-360.md).
- Kinect One can lose its USB connection while streaming. The app attempts to reopen the stream when the device returns. See the [USB guide](docs/usb-findings.md).
- The live scanner tracks a subject that holds its pose. Large changes in pose are outside the rigid tracker’s scope. Full turns of real people and clean dual-sensor bust scans remain unvalidated. See the [live scanner guide](docs/live-scanner.md) and [dual scan guide](docs/dual-scan.md).
- The [Toolkit inventory](docs/next-capabilities.md) records demos that remain outside the studio.

## Data, privacy and licenses

Processing runs locally. Web and MCP captures go to `captures/`. The local studio keeps its MCP credential in `data/`. The desktop studio and command line can write to a path you choose. See [Privacy](PRIVACY.md) for what the app stores and what its local interfaces expose. Third-party terms are in [Third-party notices](THIRD_PARTY_NOTICES.md) and `licenses/`.
