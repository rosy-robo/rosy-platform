#!/usr/bin/env python3
"""Unified camera source abstraction (file, HTTP, Fleet, OpenCV, Cell, callable) for OMX grasp."""
from __future__ import annotations

import contextlib, ssl, sys, tempfile, time, urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np

try:
    from . import cell_site_camera
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cell_site_camera

SCHEMA = "rosy.omx-camera-frame.v1"
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
_KINDS = ("file", "http", "fleet", "opencv", "cell", "callable")
_INFER = (("url", "http"), ("fleet_url", "fleet"), ("device", "opencv"), ("cell", "cell"), ("fn", "callable"), ("path", "file"))


class CameraSourceError(RuntimeError):
    """Raised when a camera source specification or frame capture fails."""


def normalize_spec(spec: Any, *, role: str | None = None, source_id: str | None = None) -> dict[str, Any]:
    """Normalize a bare path/URL/device/callable or config dict into a tagged source spec."""
    if callable(spec):
        out: dict[str, Any] = {"kind": "callable", "fn": spec}
    elif isinstance(spec, int) and not isinstance(spec, bool):
        out = {"kind": "opencv", "device": spec}
    elif isinstance(spec, (str, Path)):
        s = str(spec)
        if s.startswith(("http://", "https://")): out = {"kind": "http", "url": s}
        elif s.startswith(("rtsp://", "/dev/video")): out = {"kind": "opencv", "device": s}
        else: out = {"kind": "file", "path": s}
    elif isinstance(spec, dict):
        out = dict(spec)
        if not out.get("kind"):
            out["kind"] = next((k for key, k in _INFER if out.get(key) is not None), None)
    else:
        raise CameraSourceError(f"unsupported camera spec type: {type(spec).__name__}")
    if out.get("kind") not in _KINDS:
        raise CameraSourceError(f"unknown or missing camera source kind: {out.get('kind')!r}")
    resolved_role = str(role or out.get("role") or source_id or out.get("source_id") or "free")
    out["role"] = resolved_role
    out["source_id"] = str(source_id or out.get("source_id") or resolved_role)
    return out


def _load_depth_mm(depth_path: str | Path, *, depth_scale_mm: float = 1.0) -> np.ndarray:
    """Load a 2D depth map (.npy or 16-bit PNG) as float32 mm; <=0 or non-finite becomes NaN."""
    p = Path(depth_path).expanduser()
    if not p.is_file():
        raise CameraSourceError(f"depth file not found: {p}")
    try:
        arr = np.load(str(p), allow_pickle=False) if p.suffix.lower() == ".npy" else cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    except Exception as exc:
        raise CameraSourceError(f"failed to load depth {p}: {exc}") from exc
    if arr is None:
        raise CameraSourceError(f"unreadable depth image: {p}")
    arr = np.asarray(arr)
    if arr.ndim != 2 or arr.size == 0:
        raise CameraSourceError(f"depth map must be non-empty 2D, got shape {arr.shape}")
    depth = arr.astype(np.float32) * np.float32(depth_scale_mm)
    depth[~np.isfinite(depth) | (depth <= 0)] = np.nan
    return depth


def _validate_bgr(bgr: Any, source_id: str) -> np.ndarray:
    if not isinstance(bgr, np.ndarray) or bgr.ndim != 3 or bgr.size == 0 or bgr.shape[2] != 3:
        raise CameraSourceError(f"{source_id}: expected non-empty HxWx3 BGR ndarray, got {getattr(bgr, 'shape', type(bgr).__name__)}")
    if bgr.dtype != np.uint8:
        if np.issubdtype(bgr.dtype, np.integer) and int(bgr.min()) >= 0 and int(bgr.max()) <= 255:
            return bgr.astype(np.uint8)
        raise CameraSourceError(f"{source_id}: expected uint8 BGR ndarray, got {bgr.dtype}")
    return bgr


def _capture_file(norm: dict[str, Any]) -> tuple[np.ndarray, np.ndarray | None, dict[str, Any]]:
    if not norm.get("path"):
        raise CameraSourceError(f"{norm['source_id']}: missing file path")
    p = Path(norm["path"]).expanduser()
    if p.is_dir():
        files = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS]
        if not files:
            raise CameraSourceError(f"{norm['source_id']}: no image files in directory {p}")
        target = max(files, key=lambda f: (f.stat().st_mtime_ns, f.name))
    elif p.is_file():
        target = p
    else:
        raise CameraSourceError(f"{norm['source_id']}: image path not found: {p}")
    bgr = cv2.imread(str(target), cv2.IMREAD_COLOR)
    if bgr is None:
        raise CameraSourceError(f"{norm['source_id']}: failed to decode image {target}")
    depth_mm = _load_depth_mm(norm["depth_path"], depth_scale_mm=float(norm.get("depth_scale_mm", 1.0))) if norm.get("depth_path") else None
    return bgr, depth_mm, {"path": str(target)}


def _capture_http(norm: dict[str, Any]) -> tuple[np.ndarray, None, dict[str, Any]]:
    url = norm.get("url")
    if not url:
        raise CameraSourceError(f"{norm['source_id']}: missing url")
    ctx = ssl.create_default_context(cafile=str(Path(norm["ca_file"]).expanduser())) if norm.get("ca_file") else None
    try:
        req = urllib.request.Request(url, headers=dict(norm.get("headers") or {}))
        with urllib.request.urlopen(req, timeout=float(norm.get("timeout_s", 5.0)), context=ctx) as resp:
            raw = resp.read()
    except Exception as exc:
        raise CameraSourceError(f"{norm['source_id']}: http capture failed: {exc}") from exc
    bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
    if bgr is None:
        raise CameraSourceError(f"{norm['source_id']}: invalid or empty http image from {url}")
    return bgr, None, {"url": url, "bytes": len(raw)}


def _capture_fleet(norm: dict[str, Any], scratch_dir: str | Path | None) -> tuple[np.ndarray, None, dict[str, Any]]:
    cm = tempfile.TemporaryDirectory() if scratch_dir is None else contextlib.nullcontext(scratch_dir)
    with cm as tmp:
        res = cell_site_camera.fleet_frame(norm, Path(tmp))
        if not isinstance(res, dict) or not res.get("path"):
            raise CameraSourceError(f"{norm['source_id']}: fleet capture failed: {res!r}")
        bgr = cv2.imread(str(res["path"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise CameraSourceError(f"{norm['source_id']}: failed to decode fleet frame {res['path']}")
        return bgr, None, {"path": str(res["path"]), "source": res.get("source"), "at": res.get("at")}


def _capture_opencv(norm: dict[str, Any]) -> tuple[np.ndarray, None, dict[str, Any]]:
    device = norm.get("device")
    if device is None:
        raise CameraSourceError(f"{norm['source_id']}: missing opencv device")
    cap = cv2.VideoCapture(device)
    try:
        if not cap.isOpened():
            raise CameraSourceError(f"{norm['source_id']}: cannot open opencv device {device!r}")
        for prop, key in ((cv2.CAP_PROP_FRAME_WIDTH, "width"), (cv2.CAP_PROP_FRAME_HEIGHT, "height")):
            if norm.get(key) is not None:
                cap.set(prop, float(norm[key]))
        warmup, frame = max(0, int(norm.get("warmup_frames", 1))), None
        for _ in range(warmup + 1):
            ok, frame = cap.read()
            if not ok or frame is None:
                raise CameraSourceError(f"{norm['source_id']}: opencv read failed on {device!r}")
        return frame, None, {"device": device, "warmup_frames": warmup}
    finally:
        cap.release()


def _capture_cell(norm: dict[str, Any]) -> tuple[Any, None, dict[str, Any]]:
    cell, cam_name = norm.get("cell"), norm.get("camera") or norm["role"]
    if cell is None:
        raise CameraSourceError(f"{norm['source_id']}: missing cell instance")
    try:
        return cell.frame(cam_name), None, {"camera": cam_name}
    except Exception as exc:
        if isinstance(exc, CameraSourceError):
            raise
        raise CameraSourceError(f"{norm['source_id']}: cell.frame({cam_name!r}) failed: {exc}") from exc


def _capture_callable(norm: dict[str, Any]) -> tuple[Any, np.ndarray | None, dict[str, Any]]:
    fn = norm.get("fn")
    if not callable(fn):
        raise CameraSourceError(f"{norm['source_id']}: callable source requires callable fn")
    try:
        res = fn()
    except Exception as exc:
        if isinstance(exc, CameraSourceError):
            raise
        raise CameraSourceError(f"{norm['source_id']}: callable source failed: {exc}") from exc
    if isinstance(res, dict):
        bgr, depth_mm = res.get("bgr"), res.get("depth_mm")
    elif isinstance(res, (tuple, list)) and len(res) == 2:
        bgr, depth_mm = res
    elif isinstance(res, np.ndarray):
        bgr, depth_mm = res, None
    else:
        raise CameraSourceError(f"{norm['source_id']}: unsupported callable return type {type(res).__name__}")
    if depth_mm is not None:
        depth_mm = np.asarray(depth_mm, dtype=np.float32)
        if depth_mm.ndim != 2 or depth_mm.size == 0:
            raise CameraSourceError(f"{norm['source_id']}: depth_mm must be non-empty 2D, got {depth_mm.shape}")
    return bgr, depth_mm, {}


_SIMPLE_CAPTURES = {"file": _capture_file, "http": _capture_http, "opencv": _capture_opencv, "cell": _capture_cell, "callable": _capture_callable}


def capture_frame(spec: Any, *, role: str | None = None, source_id: str | None = None, scratch_dir: str | Path | None = None) -> dict[str, Any]:
    """Capture one validated BGR frame (and optional depth_mm) from a normalized camera source."""
    norm = normalize_spec(spec, role=role, source_id=source_id)
    kind = norm["kind"]
    bgr, depth_mm, meta = _capture_fleet(norm, scratch_dir) if kind == "fleet" else _SIMPLE_CAPTURES[kind](norm)
    cam_meta = norm.get("camera")
    return {
        "schema": SCHEMA, "source_id": norm["source_id"], "kind": kind, "role": norm["role"],
        "timestamp": time.time(), "bgr": _validate_bgr(bgr, norm["source_id"]), "depth_mm": depth_mm,
        "camera": dict(cam_meta) if isinstance(cam_meta, dict) else ({"name": cam_meta} if cam_meta else {}),
        "meta": meta,
    }


def capture_bundle(specs: dict[str, Any] | list[Any] | tuple[Any, ...], *, best_effort: bool = False, scratch_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Capture frames from a dict or sequence of camera specs; fail-closed unless best_effort=True."""
    if isinstance(specs, dict):
        items = [(str(k), v) for k, v in specs.items()]
    elif isinstance(specs, (list, tuple)):
        items = [(str(v.get("source_id") or v.get("role")) if isinstance(v, dict) and (v.get("source_id") or v.get("role")) else f"source_{i}", v) for i, v in enumerate(specs)]
    else:
        raise CameraSourceError(f"specs must be dict or list, got {type(specs).__name__}")
    out: dict[str, dict[str, Any]] = {}
    for name, spec in items:
        try:
            frame = capture_frame(spec, source_id=name, scratch_dir=scratch_dir)
            frame["ok"] = True
            out[name] = frame
        except CameraSourceError as exc:
            if not best_effort:
                raise
            out[name] = {"ok": False, "source_id": name, "error": str(exc)}
    return out


class SourceCellAdapter:
    """Expose heterogeneous camera sources behind the Cell `.frame(name)` contract."""

    def __init__(self, specs: dict[str, Any], *, scratch_dir: str | Path | None = None) -> None:
        self._specs: dict[str, dict[str, Any]] = {}
        self._scratch_dir = scratch_dir
        for name, spec in specs.items():
            self.register(name, spec)

    def register(self, name: str, spec: Any) -> None:
        key = str(name)
        self._specs[key] = normalize_spec(spec, source_id=key)

    def roles(self) -> list[str]: return list(self._specs.keys())

    def sample(self, name: str) -> dict[str, Any]:
        if name not in self._specs:
            raise CameraSourceError(f"unknown camera source: {name!r}")
        return capture_frame(self._specs[name], scratch_dir=self._scratch_dir)

    def frame(self, name: str) -> np.ndarray: return self.sample(name)["bgr"]

    def depth_mm(self, name: str) -> np.ndarray | None: return self.sample(name)["depth_mm"]

    def bundle(self, *, best_effort: bool = False) -> dict[str, dict[str, Any]]:
        return capture_bundle(self._specs, best_effort=best_effort, scratch_dir=self._scratch_dir)
