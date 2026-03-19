import glob
import json
import os
import re
import select as _sel
import shlex
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


APP_DIR = Path(__file__).parent
STATIC_DIR = APP_DIR / "static"

MEDIAMTX_HOST = os.getenv("MEDIAMTX_HOST", "mediamtx")
MEDIAMTX_RTSP_PORT = int(os.getenv("MEDIAMTX_RTSP_PORT", "8554"))
PUBLIC_HOST = os.getenv("PUBLIC_HOST", "localhost")
PUBLIC_RTSP_PORT = int(os.getenv("PUBLIC_RTSP_PORT", "8554"))
PUBLIC_HLS_PORT = int(os.getenv("PUBLIC_HLS_PORT", "18888"))
PUBLIC_WEBRTC_PORT = int(os.getenv("PUBLIC_WEBRTC_PORT", "8889"))
FFMPEG_VIDEO_CODEC = os.getenv("FFMPEG_VIDEO_CODEC", "h264_v4l2m2m")
FFMPEG_PRESET = os.getenv("FFMPEG_PRESET", "")
RPICAM_BIN = os.getenv("RPICAM_BIN", "/host/usr/bin/rpicam-vid")
RPICAM_STILL_BIN = os.getenv("RPICAM_STILL_BIN", "/host/usr/bin/rpicam-still")
RPICAM_LD_LIBRARY_PATH = os.getenv(
    "RPICAM_LD_LIBRARY_PATH",
    "/host/usr/lib/aarch64-linux-gnu:/host/lib/aarch64-linux-gnu",
)
RPICAM_IPA_MODULE_PATH = os.getenv(
    "RPICAM_IPA_MODULE_PATH",
    "/host/usr/lib/aarch64-linux-gnu/libcamera/ipa",
)
RPICAM_IPA_PROXY_PATH = os.getenv(
    "RPICAM_IPA_PROXY_PATH",
    "/host/usr/libexec/aarch64-linux-gnu/libcamera",
)
RPICAM_TUNING_DIR = os.getenv(
    "RPICAM_TUNING_DIR",
    "/host/usr/share/libcamera/ipa/rpi/vc4",
)
SNAPSHOT_DIR = Path(os.getenv("SNAPSHOT_DIR", "/data/snapshots"))
SNAPSHOT_DEFAULT_FORMAT = os.getenv("SNAPSHOT_DEFAULT_FORMAT", "jpg").lower()
SNAPSHOT_DEFAULT_JPEG_QUALITY = int(os.getenv("SNAPSHOT_DEFAULT_JPEG_QUALITY", "100"))
SNAPSHOT_DEFAULT_BACKEND = os.getenv("SNAPSHOT_DEFAULT_BACKEND", "auto")
SNAPSHOT_FORMATS = {"jpg", "png", "dng"}
RPICAM_H264_MAX_MACROBLOCKS = 8704
CSI_STREAM_PRESETS = [
    {"width": 4056, "height": 3040, "label": "4056 x 3040 (nativa)"},
    {"width": 3840, "height": 2160, "label": "3840 x 2160"},
    {"width": 2592, "height": 1944, "label": "2592 x 1944"},
    {"width": 2304, "height": 1296, "label": "2304 x 1296"},
    {"width": 2028, "height": 1520, "label": "2028 x 1520 (modo sensor)"},
    {"width": 2028, "height": 1080, "label": "2028 x 1080 (modo sensor)"},
    {"width": 1920, "height": 1080, "label": "1920 x 1080"},
    {"width": 1664, "height": 1248, "label": "1664 x 1248"},
    {"width": 1640, "height": 1232, "label": "1640 x 1232"},
    {"width": 1536, "height": 864, "label": "1536 x 864"},
    {"width": 1332, "height": 990, "label": "1332 x 990 (modo sensor)"},
    {"width": 1280, "height": 720, "label": "1280 x 720"},
    {"width": 1024, "height": 768, "label": "1024 x 768"},
    {"width": 800, "height": 600, "label": "800 x 600"},
    {"width": 640, "height": 480, "label": "640 x 480"},
]


class StartStreamRequest(BaseModel):
    camera: str = Field(default="/dev/video0", description="/dev/videoX")
    path: str = Field(..., pattern=r"^[a-zA-Z0-9_\-]+$")
    width: int = 1280
    height: int = 720
    fps: int = 30
    bitrate: str = "2500k"
    input_format: Optional[str] = None
    backend: str = Field(default="auto", pattern=r"^(auto|v4l2|rpicam)$")
    camera_id: int = 0


class StopStreamRequest(BaseModel):
    path: str


class SnapshotSettingsUpdate(BaseModel):
    format: Optional[str] = Field(default=None, pattern=r"^(jpg|png|dng)$")
    jpeg_quality: Optional[int] = Field(default=None, ge=1, le=100)
    backend: Optional[str] = Field(default=None, pattern=r"^(auto|v4l2|rpicam)$")


class SnapshotCaptureRequest(BaseModel):
    camera: str = Field(default="/dev/video0", description="/dev/videoX")
    camera_id: int = 0
    backend: str = Field(default="auto", pattern=r"^(auto|v4l2|rpicam)$")
    width: int = 1920
    height: int = 1080
    input_format: Optional[str] = None
    format: Optional[str] = Field(default=None, pattern=r"^(jpg|png|dng)$")
    jpeg_quality: Optional[int] = Field(default=None, ge=1, le=100)
    filename: Optional[str] = Field(default=None, pattern=r"^[a-zA-Z0-9_\-\.]+$")


@dataclass
class StreamProcess:
    path: str
    camera: str
    backend: str
    cmds: List[List[str]]
    procs: List[subprocess.Popen]
    started_at: float = 0.0


STREAMS: Dict[str, StreamProcess] = {}
SNAPSHOT_SETTINGS = {
    "format": SNAPSHOT_DEFAULT_FORMAT if SNAPSHOT_DEFAULT_FORMAT in SNAPSHOT_FORMATS else "jpg",
    "jpeg_quality": max(1, min(100, SNAPSHOT_DEFAULT_JPEG_QUALITY)),
    "backend": SNAPSHOT_DEFAULT_BACKEND if SNAPSHOT_DEFAULT_BACKEND in ("auto", "v4l2", "rpicam") else "auto",
}

SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="rpistream")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/snapshots", StaticFiles(directory=str(SNAPSHOT_DIR)), name="snapshots")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _camera_name(video_node: str) -> str:
    dev = Path(video_node).name
    return _read_text(Path("/sys/class/video4linux") / dev / "name") or dev


def _is_probably_physical_camera(name: str) -> bool:
    low = name.lower()
    ignored = ["bcm2835", "codec", "isp", "rpi-hevc", "rpivid"]
    return not any(x in low for x in ignored)


def _rpicam_env() -> dict:
    """Environment dict for rpicam-vid / rpicam-still subprocesses."""
    return {
        **os.environ,
        "LD_LIBRARY_PATH": RPICAM_LD_LIBRARY_PATH,
        "LIBCAMERA_IPA_MODULE_PATH": RPICAM_IPA_MODULE_PATH,
        "LIBCAMERA_IPA_PROXY_PATH": RPICAM_IPA_PROXY_PATH,
    }


CSI_CAMERAS_FILE = Path("/data/csi-cameras.txt")


def _rpicam_list_cameras() -> List[dict]:
    """Parse output of rpicam-vid --list-cameras (try live, fallback to file)."""
    out = ""
    # Try running rpicam-vid directly
    if _rpicam_available():
        try:
            out = subprocess.check_output(
                [RPICAM_BIN, "--list-cameras"],
                stderr=subprocess.STDOUT, env=_rpicam_env(), timeout=10,
            ).decode("utf-8", errors="ignore")
        except Exception:
            out = ""
    # Fallback: read from host-generated file
    if "Available cameras" not in out and CSI_CAMERAS_FILE.exists():
        try:
            out = CSI_CAMERAS_FILE.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            out = ""
    if not out:
        return []

    cameras = []
    current = None
    current_mode = None
    for line in out.splitlines():
        # "0 : imx477 [4056x3040 12-bit RGGB] (/base/soc/...)"
        cam_match = re.match(r"^\s*(\d+)\s*:\s*(\S+)\s+\[([^\]]+)\]\s+\(([^)]+)\)", line)
        if cam_match:
            current = {
                "camera_id": int(cam_match.group(1)),
                "sensor": cam_match.group(2),
                "sensor_info": cam_match.group(3),
                "path": cam_match.group(4),
                "modes": [],
            }
            cameras.append(current)
            current_mode = None
            continue

        if current is None:
            continue

        # "'SRGGB10_CSI2P' : 1332x990 [120.50 fps ..."
        mode_match = re.match(r"^\s*(?:Modes:\s+)?'(\S+)'\s*:\s*(\d+)x(\d+)\s+\[(\d+(?:\.\d+)?)\s*fps", line)
        if mode_match:
            current_mode = {
                "format": mode_match.group(1),
                "width": int(mode_match.group(2)),
                "height": int(mode_match.group(3)),
                "fps": float(mode_match.group(4)),
            }
            current["modes"].append(current_mode)
            continue

        # "                  2028x1080 [74.74 fps ..."
        res_match = re.match(r"^\s+(\d+)x(\d+)\s+\[(\d+(?:\.\d+)?)\s*fps", line)
        if res_match and current is not None:
            last_fmt = current["modes"][-1]["format"] if current["modes"] else "unknown"
            current_mode = {
                "format": last_fmt,
                "width": int(res_match.group(1)),
                "height": int(res_match.group(2)),
                "fps": float(res_match.group(3)),
            }
            current["modes"].append(current_mode)

    return cameras


def _find_tuning_file(sensor: str) -> Optional[str]:
    """Find tuning JSON for a given sensor name."""
    tuning_dir = Path(RPICAM_TUNING_DIR)
    if not tuning_dir.is_dir():
        return None
    # Direct match: imx477.json
    direct = tuning_dir / f"{sensor}.json"
    if direct.exists():
        return str(direct)
    # Case-insensitive search
    for f in tuning_dir.iterdir():
        if f.suffix == ".json" and f.stem.lower() == sensor.lower():
            return str(f)
    return None


def _format_fps_value(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def _h264_macroblocks(width: int, height: int) -> int:
    return ((width + 15) // 16) * ((height + 15) // 16)


def _matching_csi_modes(camera_id: int, width: int, height: int) -> List[dict]:
    csi = next((c for c in _CSI_CAMERAS if c["camera_id"] == camera_id), None)
    if not csi:
        return []

    modes = csi.get("modes", [])
    covering = [m for m in modes if m["width"] >= width and m["height"] >= height]
    return covering or modes


def _sorted_resolutions(resolutions: List[dict]) -> List[dict]:
    return sorted(
        resolutions,
        key=lambda x: (x["width"] * x["height"], x["width"], x["height"]),
        reverse=True,
    )


def _max_resolution(resolutions: List[dict]) -> Optional[dict]:
    ordered = _sorted_resolutions(resolutions)
    return ordered[0] if ordered else None


def _csi_stream_resolutions(csi: dict) -> List[dict]:
    allowed = []
    seen = set()
    for m in csi.get("modes", []):
        key = (m["width"], m["height"])
        if key in seen:
            continue
        if _h264_macroblocks(m["width"], m["height"]) > RPICAM_H264_MAX_MACROBLOCKS:
            continue
        seen.add(key)
        allowed.append({"width": m["width"], "height": m["height"]})
    return _sorted_resolutions(allowed)


def _csi_stream_max_fps(csi: dict, width: int, height: int) -> Optional[float]:
    modes = _matching_csi_modes(csi["camera_id"], width, height)
    if not modes:
        return None
    return max(float(m["fps"]) for m in modes)


def _build_csi_fps_options(max_fps: Optional[float]) -> List[int]:
    max_int = int(max_fps) if max_fps and max_fps >= 1 else 0
    if not max_int:
        return [30]

    common = [120, 100, 90, 75, 60, 50, 48, 30, 25, 24, 15, 10, 5, 1]
    opts = [f for f in common if f <= max_int]
    if max_int not in opts:
        opts.insert(0, max_int)
    return sorted(set(opts), reverse=True)


def _csi_stream_presets(csi: dict) -> List[dict]:
    modes = csi.get("modes", [])
    if not modes:
        return []

    max_width = max(m["width"] for m in modes)
    max_height = max(m["height"] for m in modes)
    presets = []
    seen = set()
    for preset in CSI_STREAM_PRESETS:
        key = (preset["width"], preset["height"])
        if key in seen:
            continue
        if preset["width"] > max_width or preset["height"] > max_height:
            continue
        if _h264_macroblocks(preset["width"], preset["height"]) > RPICAM_H264_MAX_MACROBLOCKS:
            continue
        seen.add(key)
        max_fps = _csi_stream_max_fps(csi, preset["width"], preset["height"])
        item = dict(preset)
        item["fps_options"] = _build_csi_fps_options(max_fps)
        item["max_fps"] = int(max_fps) if max_fps and max_fps.is_integer() else max_fps
        presets.append(item)
    return _sorted_resolutions(presets)


def _validate_rpicam_request(req: StartStreamRequest) -> None:
    macroblocks = _h264_macroblocks(req.width, req.height)
    if macroblocks > RPICAM_H264_MAX_MACROBLOCKS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported H.264 stream size for rpicam: {req.width}x{req.height}. "
                f"The Raspberry Pi H.264 pipeline is limited to about 8704 macroblocks "
                f"(Level 4.2), and this request needs {macroblocks}. "
                f"Use 2028x1080 or smaller for streaming, or keep higher resolutions for snapshots."
            ),
        )

    modes = _matching_csi_modes(req.camera_id, req.width, req.height)
    if not modes:
        return

    max_fps = max(float(m["fps"]) for m in modes)
    if req.fps <= max_fps:
        return

    supported_modes = ", ".join(
        f'{m["width"]}x{m["height"]}@{_format_fps_value(float(m["fps"]))}fps ({m["format"]})'
        for m in sorted(
            modes,
            key=lambda m: (m["width"] * m["height"], float(m["fps"])),
            reverse=True,
        )
    )
    raise HTTPException(
        status_code=400,
        detail=(
            f"Unsupported CSI mode request: {req.width}x{req.height} @ {req.fps}fps. "
            f"Estimated maximum is {_format_fps_value(max_fps)}fps for camera_id={req.camera_id}. "
            f"Compatible native modes: {supported_modes}"
        ),
    )


# Cache CSI camera info at startup
_CSI_CAMERAS: List[dict] = []


def _refresh_csi_cameras() -> None:
    global _CSI_CAMERAS
    _CSI_CAMERAS = _rpicam_list_cameras()


def _has_video_capture(dev: str) -> bool:
    """Check if device supports video capture (not just metadata)."""
    try:
        out = subprocess.check_output(
            ["v4l2-ctl", "--device", dev, "--all"],
            stderr=subprocess.STDOUT, timeout=3,
        ).decode("utf-8", errors="ignore")
        # Check Device Caps (not Driver Caps) for Video Capture
        parts = out.split("Device Caps")
        if len(parts) >= 2:
            return "Video Capture" in parts[1].split("\n")[0:3].__repr__()
        return "Video Capture" in out
    except Exception:
        return True  # Si falla el check, no filtrar


def _is_device_busy(dev: str) -> bool:
    """Try a quick ffmpeg probe to see if the device is busy."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
             "-f", "v4l2", "-t", "0.01", "-i", dev, "-f", "null", "-"],
            capture_output=True, timeout=4,
        )
        if r.returncode != 0 and b"busy" in (r.stderr or b"").lower():
            return True
        return False
    except subprocess.TimeoutExpired:
        return False  # Timeout = device responded, just slow
    except Exception:
        return False


def _rpicam_available() -> bool:
    return shutil.which(RPICAM_BIN) is not None


def _rpicam_still_available() -> bool:
    return shutil.which(RPICAM_STILL_BIN) is not None


def _active_streams_by_camera() -> Dict[str, List[str]]:
    active: Dict[str, List[str]] = {}
    for path, stream in STREAMS.items():
        if not _stream_running(stream):
            continue
        active.setdefault(stream.camera, []).append(path)
    return active


def list_cameras(check_busy: bool = False) -> List[dict]:
    active_streams = _active_streams_by_camera()
    cameras = []
    for dev in sorted(glob.glob("/dev/video*")):
        name = _camera_name(dev)
        if not _is_probably_physical_camera(name):
            continue
        if not _has_video_capture(dev):
            continue
        active_paths = active_streams.get(dev, [])
        busy = bool(active_paths) or (_is_device_busy(dev) if check_busy else False)
        busy_reason = "internal_stream" if active_paths else ("probe" if busy else None)
        cameras.append(
            {
                "device": dev,
                "name": name,
                "exists": Path(dev).exists(),
                "is_probably_physical_camera": True,
                "busy": busy,
                "busy_reason": busy_reason,
                "active_streams": active_paths,
            }
        )
    cameras.sort(key=lambda c: (c.get("busy") or False, c["device"]))
    return cameras


def _target_rtsp(path: str) -> str:
    return f"rtsp://{MEDIAMTX_HOST}:{MEDIAMTX_RTSP_PORT}/{path}"


def _parse_bitrate_to_bps(value: str) -> int:
    raw = value.strip().lower()
    if raw.endswith("k"):
        return int(float(raw[:-1]) * 1_000)
    if raw.endswith("m"):
        return int(float(raw[:-1]) * 1_000_000)
    return int(raw)


def _select_backend(req: StartStreamRequest) -> str:
    if req.backend in ("v4l2", "rpicam"):
        return req.backend

    name = _camera_name(req.camera).lower() if Path(req.camera).exists() else ""
    if "unicam" in name and _rpicam_available():
        return "rpicam"

    return "v4l2"


def _select_snapshot_backend(camera: str, backend: str) -> str:
    if backend in ("v4l2", "rpicam"):
        return backend

    name = _camera_name(camera).lower() if Path(camera).exists() else ""
    if "unicam" in name and _rpicam_still_available():
        return "rpicam"

    return "v4l2"


def _detect_best_input_format(camera: str) -> Optional[str]:
    """Return 'mjpeg' if camera supports MJPG, else None (YUYV fallback)."""
    try:
        out = subprocess.check_output(
            ["v4l2-ctl", "--device", camera, "--list-formats-ext"],
            stderr=subprocess.STDOUT, timeout=5,
        ).decode("utf-8", errors="ignore")
        if "'MJPG'" in out:
            return "mjpeg"
    except Exception:
        pass
    return None


def _build_ffmpeg_v4l2_command(req: StartStreamRequest) -> List[str]:
    if not Path(req.camera).exists():
        raise HTTPException(status_code=400, detail=f"Camera not found: {req.camera}")

    # Auto-detectar formato de entrada si no se especificó
    input_format = req.input_format
    if not input_format:
        input_format = _detect_best_input_format(req.camera)

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-f",
        "v4l2",
        "-framerate",
        str(req.fps),
        "-video_size",
        f"{req.width}x{req.height}",
    ]

    if input_format:
        cmd += ["-input_format", input_format]

    cmd += ["-i", req.camera, "-an"]

    if FFMPEG_VIDEO_CODEC != "copy":
        cmd += ["-vf", "format=nv12", "-c:v", FFMPEG_VIDEO_CODEC]
        if FFMPEG_PRESET:
            cmd += ["-preset", FFMPEG_PRESET]
        cmd += ["-b:v", req.bitrate]
    else:
        cmd += ["-c:v", "copy"]

    cmd += [
        "-flush_packets",
        "1",
        "-muxdelay",
        "0",
        "-muxpreload",
        "0",
        "-f",
        "rtsp",
        "-rtsp_transport",
        "tcp",
        _target_rtsp(req.path),
    ]
    return cmd


def _build_rpicam_pipeline(req: StartStreamRequest) -> List[List[str]]:
    if not _rpicam_available():
        raise HTTPException(status_code=500, detail=f"{RPICAM_BIN} is not available in container")

    rpicam_cmd = [
        RPICAM_BIN,
        "--nopreview",
        "--timeout",
        "0",
        "--codec",
        "h264",
        "--inline",
        "--width",
        str(req.width),
        "--height",
        str(req.height),
        "--framerate",
        str(req.fps),
        "--intra",
        str(req.fps),
        "--bitrate",
        str(_parse_bitrate_to_bps(req.bitrate)),
        "--camera",
        str(req.camera_id),
        "--awb", "auto",
        "--denoise", "auto",
        "--output",
        "-",
    ]
    # Auto-detect tuning file from sensor
    csi = next((c for c in _CSI_CAMERAS if c["camera_id"] == req.camera_id), None)
    tuning = _find_tuning_file(csi["sensor"]) if csi else None
    if tuning:
        rpicam_cmd += ["--tuning-file", tuning]

    ffmpeg_cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-f",
        "h264",
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "copy",
        "-flush_packets",
        "1",
        "-muxdelay",
        "0",
        "-muxpreload",
        "0",
        "-f",
        "rtsp",
        "-rtsp_transport",
        "tcp",
        _target_rtsp(req.path),
    ]

    return [rpicam_cmd, ffmpeg_cmd]


def _process_running(proc: subprocess.Popen) -> bool:
    return proc.poll() is None


def _stream_running(stream: StreamProcess) -> bool:
    return all(_process_running(p) for p in stream.procs)


def _collect_stderr(proc: subprocess.Popen) -> str:
    if proc.stderr is None:
        return ""
    try:
        if proc.poll() is None:
            # Proceso vivo: intentar lectura no bloqueante
            if _sel.select([proc.stderr], [], [], 0)[0]:
                data = os.read(proc.stderr.fileno(), 4096)
            else:
                return ""
        else:
            data = proc.stderr.read() or b""
        if isinstance(data, bytes):
            return data.decode("utf-8", errors="ignore").strip()
        return str(data).strip()
    except Exception:
        return ""


def _stop_processes(procs: List[subprocess.Popen]) -> None:
    for proc in reversed(procs):
        if proc.poll() is not None:
            continue
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _start_stream_processes(req: StartStreamRequest, backend: str) -> StreamProcess:
    if backend == "v4l2":
        ffmpeg_cmd = _build_ffmpeg_v4l2_command(req)
        ffmpeg_proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        procs = [ffmpeg_proc]
        cmds = [ffmpeg_cmd]
    else:
        _validate_rpicam_request(req)
        rpicam_cmd, ffmpeg_cmd = _build_rpicam_pipeline(req)
        rpicam_proc = subprocess.Popen(
            rpicam_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_rpicam_env(),
        )
        ffmpeg_proc = subprocess.Popen(
            ffmpeg_cmd,
            stdin=rpicam_proc.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if rpicam_proc.stdout:
            rpicam_proc.stdout.close()
        procs = [rpicam_proc, ffmpeg_proc]
        cmds = [rpicam_cmd, ffmpeg_cmd]

    time.sleep(1.0)
    if not all(_process_running(p) for p in procs):
        details = [x for x in (_collect_stderr(p) for p in procs) if x]
        _stop_processes(procs)
        raise HTTPException(status_code=500, detail=("\n".join(details) or "stream exited during startup"))

    return StreamProcess(path=req.path, camera=req.camera, backend=backend, cmds=cmds, procs=procs, started_at=time.time())


def _camera_capabilities(camera: str) -> dict:
    if not Path(camera).exists():
        raise HTTPException(status_code=404, detail=f"Camera not found: {camera}")

    cmd = ["v4l2-ctl", "--device", camera, "--list-formats-ext"]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=5)
        text = out.decode("utf-8", errors="ignore")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cannot read camera capabilities: {exc}")

    formats = []
    current_fmt = None
    current_res = None
    for line in text.splitlines():
        fmt_match = re.search(r"\[\d+\]:\s+'([^']+)'\s+\(([^)]+)\)", line)
        if fmt_match:
            current_fmt = {
                "pixel_format": fmt_match.group(1),
                "description": fmt_match.group(2),
                "resolutions": [],
            }
            formats.append(current_fmt)
            current_res = None
            continue

        size_match = re.search(r"Size:\s+Discrete\s+(\d+)x(\d+)", line)
        if size_match and current_fmt is not None:
            current_res = {
                "width": int(size_match.group(1)),
                "height": int(size_match.group(2)),
                "fps": [],
            }
            current_fmt["resolutions"].append(current_res)
            continue

        fps_match = re.search(r"(\d+(?:\.\d+)?)\s+fps", line)
        if fps_match and current_res is not None:
            fps_val = float(fps_match.group(1))
            fps_int = int(fps_val) if fps_val == int(fps_val) else fps_val
            if fps_int not in current_res["fps"]:
                current_res["fps"].append(fps_int)

    # Resumen de resoluciones únicas (con todos los fps de todos los formatos)
    seen = set()
    resolutions = []
    for item in formats:
        for r in item["resolutions"]:
            key = (r["width"], r["height"])
            if key in seen:
                continue
            seen.add(key)
            resolutions.append({"width": r["width"], "height": r["height"]})

    resolutions = _sorted_resolutions(resolutions)

    return {
        "camera": camera,
        "name": _camera_name(camera),
        "formats": formats,
        "resolutions": resolutions,
        "snapshot_limits": {
            "max_resolution": _max_resolution(resolutions),
        },
    }


def _snapshot_file_path(ext: str, filename: Optional[str]) -> Path:
    if filename:
        out_name = filename
        if not out_name.lower().endswith(f".{ext}"):
            out_name = f"{out_name}.{ext}"
    else:
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S_%f")
        out_name = f"snapshot_{ts}.{ext}"
    return SNAPSHOT_DIR / out_name


def _run_checked(cmd: List[str], env: Optional[Dict[str, str]] = None) -> None:
    try:
        subprocess.check_output(cmd, stderr=subprocess.STDOUT, env=env, timeout=20)
    except subprocess.CalledProcessError as exc:
        msg = exc.output.decode("utf-8", errors="ignore").strip() if exc.output else str(exc)
        raise HTTPException(status_code=500, detail=msg)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


def _capture_snapshot_v4l2(req: SnapshotCaptureRequest, out_path: Path, img_format: str, jpeg_quality: int) -> None:
    if not Path(req.camera).exists():
        raise HTTPException(status_code=404, detail=f"Camera not found: {req.camera}")
    if img_format == "dng":
        raise HTTPException(status_code=400, detail="RAW/DNG snapshots are only supported with rpicam-compatible CSI cameras")

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-video_size",
        f"{req.width}x{req.height}",
    ]
    if req.input_format:
        cmd += ["-input_format", req.input_format]
    cmd += ["-i", req.camera, "-frames:v", "1"]

    if img_format == "jpg":
        ff_q = max(2, min(31, int(round((101 - jpeg_quality) / 3.2))))
        cmd += ["-q:v", str(ff_q)]

    cmd += [str(out_path)]
    _run_checked(cmd)


def _capture_snapshot_rpicam(
    req: SnapshotCaptureRequest, out_path: Path, img_format: str, jpeg_quality: int
) -> Optional[Path]:
    if not _rpicam_still_available():
        raise HTTPException(status_code=500, detail=f"{RPICAM_STILL_BIN} is not available in container")

    preview_path = None
    use_raw = img_format == "dng"
    encoding = "jpg" if img_format in ("jpg", "dng") else "png"
    output_path = out_path if img_format != "dng" else out_path.with_suffix(".jpg")
    cmd = [
        RPICAM_STILL_BIN,
        "--nopreview",
        "--timeout",
        "200",
        "--camera",
        str(req.camera_id),
        "--width",
        str(req.width),
        "--height",
        str(req.height),
        "--encoding",
        encoding,
        "--awb", "auto",
        "--denoise", "auto",
        "--output",
        str(output_path),
    ]
    if use_raw:
        cmd += ["--raw"]
        preview_path = output_path
    if encoding == "jpg":
        cmd += ["--quality", str(jpeg_quality)]
    # Auto-detect tuning file from sensor
    csi = next((c for c in _CSI_CAMERAS if c["camera_id"] == req.camera_id), None)
    tuning = _find_tuning_file(csi["sensor"]) if csi else None
    if tuning:
        cmd += ["--tuning-file", tuning]

    _run_checked(cmd, env=_rpicam_env())
    return preview_path


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.on_event("startup")
def on_startup():
    _refresh_csi_cameras()


@app.get("/api/health")
def health():
    return {"ok": True, "service": "rpistream-app"}


@app.get("/api/config")
def api_config():
    return {
        "public_host": PUBLIC_HOST,
        "public_rtsp_port": PUBLIC_RTSP_PORT,
        "public_hls_port": PUBLIC_HLS_PORT,
        "public_webrtc_port": PUBLIC_WEBRTC_PORT,
        "rpicam_available": _rpicam_available(),
        "rpicam_still_available": _rpicam_still_available(),
        "csi_cameras": _CSI_CAMERAS,
        "snapshot_settings": SNAPSHOT_SETTINGS,
    }


@app.get("/api/cameras")
def api_cameras(check_busy: bool = Query(False, description="Probe each device for busy status (slower)")):
    return {"cameras": list_cameras(check_busy=check_busy)}


@app.get("/api/cameras/capabilities")
def api_camera_capabilities(camera: str = Query(..., description="/dev/videoX")):
    caps = _camera_capabilities(camera)
    # Si es una cámara CSI (unicam), enriquecer con datos de rpicam
    name = _camera_name(camera).lower()
    if "unicam" in name and _CSI_CAMERAS:
        # Buscar la CSI camera correspondiente (por camera_id, inferido del device index)
        # unicam devices suelen ser video0/video4 para camera 0, etc.
        for csi in _CSI_CAMERAS:
            csi_caps = _csi_capabilities(csi)
            caps["csi"] = csi_caps
            caps["sensor"] = csi["sensor"]
            tuning = _find_tuning_file(csi["sensor"])
            caps["tuning_file"] = tuning
            caps["stream_limits"] = {
                "backend": "rpicam",
                "codec": "h264",
                "max_macroblocks": RPICAM_H264_MAX_MACROBLOCKS,
                "max_resolution": _max_resolution(_csi_stream_resolutions(csi)),
                "resolutions": _csi_stream_presets(csi),
            }
            caps["snapshot_limits"] = {
                "backend": "rpicam",
                "max_resolution": _max_resolution(csi_caps["resolutions"]),
            }
            break
    return caps


@app.get("/api/cameras/csi")
def api_csi_cameras():
    _refresh_csi_cameras()
    result = []
    for csi in _CSI_CAMERAS:
        result.append({
            **csi,
            "tuning_file": _find_tuning_file(csi["sensor"]),
            "capabilities": _csi_capabilities(csi),
        })
    return {"csi_cameras": result}


def _csi_capabilities(csi: dict) -> dict:
    """Convert CSI camera modes to a format similar to V4L2 capabilities."""
    formats_map: Dict[str, dict] = {}
    for m in csi.get("modes", []):
        fmt_name = m["format"]
        if fmt_name not in formats_map:
            formats_map[fmt_name] = {
                "pixel_format": fmt_name,
                "description": f"CSI {fmt_name}",
                "resolutions": [],
            }
        # Check if resolution already exists for this format
        existing = next(
            (r for r in formats_map[fmt_name]["resolutions"]
             if r["width"] == m["width"] and r["height"] == m["height"]),
            None,
        )
        if existing:
            fps_int = int(m["fps"]) if m["fps"] == int(m["fps"]) else m["fps"]
            if fps_int not in existing["fps"]:
                existing["fps"].append(fps_int)
        else:
            fps_int = int(m["fps"]) if m["fps"] == int(m["fps"]) else m["fps"]
            formats_map[fmt_name]["resolutions"].append({
                "width": m["width"],
                "height": m["height"],
                "fps": [fps_int],
            })

    formats = list(formats_map.values())
    # Resumen de resoluciones únicas
    seen = set()
    resolutions = []
    for f in formats:
        for r in f["resolutions"]:
            key = (r["width"], r["height"])
            if key not in seen:
                seen.add(key)
                resolutions.append({"width": r["width"], "height": r["height"]})
    resolutions = _sorted_resolutions(resolutions)

    return {"formats": formats, "resolutions": resolutions}


@app.get("/api/snapshot/settings")
def api_snapshot_settings():
    return {
        "settings": SNAPSHOT_SETTINGS,
        "snapshot_dir": str(SNAPSHOT_DIR),
        "formats": sorted(list(SNAPSHOT_FORMATS)),
    }


@app.post("/api/snapshot/settings")
def api_snapshot_update_settings(req: SnapshotSettingsUpdate):
    if req.format is not None:
        SNAPSHOT_SETTINGS["format"] = req.format
    if req.jpeg_quality is not None:
        SNAPSHOT_SETTINGS["jpeg_quality"] = req.jpeg_quality
    if req.backend is not None:
        SNAPSHOT_SETTINGS["backend"] = req.backend
    return {"status": "updated", "settings": SNAPSHOT_SETTINGS}


@app.post("/api/snapshot/capture")
def api_snapshot_capture(req: SnapshotCaptureRequest):
    img_format = req.format or SNAPSHOT_SETTINGS["format"]
    if img_format not in SNAPSHOT_FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported format: {img_format}")

    jpeg_quality = req.jpeg_quality if req.jpeg_quality is not None else SNAPSHOT_SETTINGS["jpeg_quality"]
    backend = _select_snapshot_backend(req.camera, req.backend if req.backend != "auto" else SNAPSHOT_SETTINGS["backend"])

    out_path = _snapshot_file_path(img_format, req.filename)
    preview_path = None

    if backend == "rpicam":
        preview_path = _capture_snapshot_rpicam(req, out_path, img_format, jpeg_quality)
    else:
        _capture_snapshot_v4l2(req, out_path, img_format, jpeg_quality)

    return {
        "status": "captured",
        "backend": backend,
        "camera": req.camera,
        "width": req.width,
        "height": req.height,
        "format": img_format,
        "jpeg_quality": jpeg_quality if img_format in ("jpg", "dng") else None,
        "file": out_path.name,
        "file_path": str(out_path),
        "download_url": f"/snapshots/{out_path.name}",
        "preview_url": f"/snapshots/{preview_path.name}" if preview_path else None,
    }


@app.get("/api/streams")
def api_streams():
    items = []
    for path, s in list(STREAMS.items()):
        running = _stream_running(s)
        error = ""
        exit_codes = []
        if not running:
            errors = [x for x in (_collect_stderr(p) for p in s.procs) if x]
            error = "\n".join(errors) if errors else "Process exited unexpectedly"
            exit_codes = [p.poll() for p in s.procs]
        uptime = round(time.time() - s.started_at) if s.started_at else 0
        items.append(
            {
                "path": path,
                "camera": s.camera,
                "backend": s.backend,
                "running": running,
                "error": error,
                "exit_codes": exit_codes,
                "uptime_seconds": uptime,
                "pids": [p.pid for p in s.procs],
                "rtsp_url": f"rtsp://{PUBLIC_HOST}:{PUBLIC_RTSP_PORT}/{path}",
                "hls_url": f"http://{PUBLIC_HOST}:{PUBLIC_HLS_PORT}/{path}/index.m3u8",
                "webrtc_whep_url": f"http://{PUBLIC_HOST}:{PUBLIC_WEBRTC_PORT}/{path}/whep",
            }
        )
    return {"streams": items}


@app.post("/api/streams/start")
def api_stream_start(req: StartStreamRequest):
    existing = STREAMS.get(req.path)
    if existing:
        if _stream_running(existing):
            raise HTTPException(status_code=409, detail=f"Stream path already active: {req.path}")
        # Limpiar stream muerto
        _stop_processes(existing.procs)
        del STREAMS[req.path]

    backend = _select_backend(req)
    stream = _start_stream_processes(req, backend)
    STREAMS[req.path] = stream

    return {
        "status": "started",
        "path": req.path,
        "camera": req.camera,
        "backend": backend,
        "pids": [p.pid for p in stream.procs],
        "commands": [shlex.join(cmd) for cmd in stream.cmds],
        "rtsp_url": f"rtsp://{PUBLIC_HOST}:{PUBLIC_RTSP_PORT}/{req.path}",
        "hls_url": f"http://{PUBLIC_HOST}:{PUBLIC_HLS_PORT}/{req.path}/index.m3u8",
        "webrtc_whep_url": f"http://{PUBLIC_HOST}:{PUBLIC_WEBRTC_PORT}/{req.path}/whep",
        "hint": "Use an external WHEP player or your web gateway to consume WebRTC.",
    }


@app.post("/api/streams/stop")
def api_stream_stop(req: StopStreamRequest):
    stream = STREAMS.pop(req.path, None)
    if not stream:
        raise HTTPException(status_code=404, detail=f"Stream not found: {req.path}")

    _stop_processes(stream.procs)
    return {"status": "stopped", "path": req.path}


@app.get("/api/debug/system")
def api_debug_system():
    data = {
        "mediamtx_host": MEDIAMTX_HOST,
        "mediamtx_rtsp_port": MEDIAMTX_RTSP_PORT,
        "public_host": PUBLIC_HOST,
        "public_rtsp_port": PUBLIC_RTSP_PORT,
        "public_hls_port": PUBLIC_HLS_PORT,
        "public_webrtc_port": PUBLIC_WEBRTC_PORT,
        "video_codec": FFMPEG_VIDEO_CODEC,
        "preset": FFMPEG_PRESET,
        "rpicam_bin": RPICAM_BIN,
        "rpicam_still_bin": RPICAM_STILL_BIN,
        "rpicam_ld_library_path": RPICAM_LD_LIBRARY_PATH,
        "rpicam_ipa_module_path": RPICAM_IPA_MODULE_PATH,
        "rpicam_tuning_dir": RPICAM_TUNING_DIR,
        "snapshot_dir": str(SNAPSHOT_DIR),
        "snapshot_settings": SNAPSHOT_SETTINGS,
        "has_rpicam": _rpicam_available(),
        "has_rpicam_still": _rpicam_still_available(),
        "cameras": list_cameras(),
    }

    try:
        out = subprocess.check_output(["ffmpeg", "-encoders"], stderr=subprocess.STDOUT)
        text = out.decode("utf-8", errors="ignore")
        data["has_h264_v4l2m2m"] = "h264_v4l2m2m" in text
    except Exception as exc:
        data["encoder_probe_error"] = str(exc)

    return data


@app.get("/api/debug/streams-json")
def api_debug_streams_json():
    safe = {}
    for k, v in STREAMS.items():
        safe[k] = {
            "path": v.path,
            "camera": v.camera,
            "backend": v.backend,
            "pids": [p.pid for p in v.procs],
            "running": _stream_running(v),
            "commands": v.cmds,
        }
    return json.loads(json.dumps(safe))
