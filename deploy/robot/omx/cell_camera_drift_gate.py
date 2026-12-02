#!/usr/bin/env python3
"""Fail-closed camera drift gate (anchor & gradient phase-correlation) for OMX cell cameras."""
from __future__ import annotations

import math, sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

try:
    from . import cell_cal_monitor, cell_camera_sources
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cell_cal_monitor  # noqa: E402
    import cell_camera_sources  # noqa: E402

SCHEMA = "rosy.omx-camera-drift-gate.v1"
DEFAULT_LIMIT_PX: dict[str, float] = {"top": 3.0, "side": 3.0, "wrist": 5.0}


def _finite_float(val: Any, *, non_neg: bool = False) -> float | None:
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if (math.isfinite(out) and (not non_neg or out >= 0.0)) else None


def _resolve_limit(camera: str, max_shift_px: float | None) -> float | None:
    raw = DEFAULT_LIMIT_PX.get(camera, 5.0) if max_shift_px is None else max_shift_px
    return _finite_float(raw, non_neg=True)


def _fail(camera: str, limit: float | None, reason: str, **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "verdict": "calibration_invalid", "allow_motion": False, "camera": camera, "limit_px": limit, "reason": reason, **extra}


def _ok(camera: str, **metrics: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "verdict": "ok", "allow_motion": True, "camera": camera, **metrics}


def check_anchor_drift(
    reference_xy: Any,
    live_xy: Any,
    *,
    camera: str = "top",
    max_shift_px: float | None = None,
    max_residual_px: float = 2.0,
) -> dict[str, Any]:
    """Verify matching (N, 2) anchor points (N >= 3) have bounded mean shift and non-rigid residual."""
    limit = _resolve_limit(camera, max_shift_px)
    max_res = _finite_float(max_residual_px, non_neg=True)
    if limit is None or max_res is None:
        return _fail(camera, limit, "invalid_threshold")

    try:
        ref, live = np.asarray(reference_xy, dtype=float), np.asarray(live_xy, dtype=float)
    except (TypeError, ValueError):
        return _fail(camera, limit, "invalid_anchor_array")

    if ref.ndim != 2 or ref.shape[1] != 2 or ref.shape != live.shape or ref.shape[0] < 3:
        return _fail(camera, limit, "invalid_anchor_shape")
    if not (np.all(np.isfinite(ref)) and np.all(np.isfinite(live))):
        return _fail(camera, limit, "non_finite_anchors")
    if len(np.unique(ref, axis=0)) < ref.shape[0] or len(np.unique(live, axis=0)) < live.shape[0]:
        return _fail(camera, limit, "duplicate_anchors")

    diff = live - ref
    dx, dy = float(np.mean(diff[:, 0])), float(np.mean(diff[:, 1]))
    shift_px = math.hypot(dx, dy)
    residual_px = float(np.max(np.linalg.norm(diff - np.array([dx, dy]), axis=1)))
    metrics = {"dx_px": round(dx, 2), "dy_px": round(dy, 2), "shift_px": round(shift_px, 2), "residual_px": round(residual_px, 2), "limit_px": limit}
    if shift_px > limit:
        return _fail(camera, limit, f"drift_exceeded:{shift_px:.2f}>{limit}", **metrics)
    if residual_px > max_res:
        return _fail(camera, limit, f"non_rigid_residual:{residual_px:.2f}>{max_res}", **metrics)
    return _ok(camera, **metrics)


def _is_valid_bgr(frame: Any) -> bool:
    return isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 3 and frame.size > 0 and frame.dtype == np.uint8


def _grad_mag(bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))


def check_frame_drift(
    ref_bgr: Any,
    live_bgr: Any,
    *,
    roi: tuple[int, int, int, int] | list[int] | None = None,
    camera: str = "top",
    max_shift_px: float | None = None,
    min_response: float = 0.25,
) -> dict[str, Any]:
    """Measure translation drift between two BGR frames via windowed gradient phase correlation."""
    limit = _resolve_limit(camera, max_shift_px)
    min_resp = _finite_float(min_response)
    if limit is None or min_resp is None:
        return _fail(camera, limit, "invalid_threshold")

    if not (_is_valid_bgr(ref_bgr) and _is_valid_bgr(live_bgr)) or ref_bgr.shape != live_bgr.shape:
        return _fail(camera, limit, "invalid_or_mismatched_frames")

    h_img, w_img = ref_bgr.shape[:2]
    if roi is not None:
        if not isinstance(roi, (tuple, list)) or len(roi) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) for v in roi):
            return _fail(camera, limit, "invalid_roi")
        x0, y0, x1, y1 = (int(v) for v in roi)
        if not (0 <= x0 < x1 <= w_img and 0 <= y0 < y1 <= h_img and (x1 - x0) >= 2 and (y1 - y0) >= 2):
            return _fail(camera, limit, "roi_out_of_bounds")
        ref_crop, live_crop = ref_bgr[y0:y1, x0:x1], live_bgr[y0:y1, x0:x1]
    else:
        if h_img < 2 or w_img < 2:
            return _fail(camera, limit, "frame_too_small")
        ref_crop, live_crop = ref_bgr, live_bgr

    h, w = ref_crop.shape[:2]
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    try:
        (dx, dy), response = cv2.phaseCorrelate(_grad_mag(ref_crop) * win, _grad_mag(live_crop) * win)
    except cv2.error as exc:
        return _fail(camera, limit, f"phase_correlate_error:{exc}")
    if not all(math.isfinite(float(v)) for v in (dx, dy, response)):
        return _fail(camera, limit, "non_finite_correlation")

    dx_f, dy_f, resp_f = float(dx), float(dy), float(response)
    shift_px = math.hypot(dx_f, dy_f)
    metrics = {"dx_px": round(dx_f, 2), "dy_px": round(dy_f, 2), "shift_px": round(shift_px, 2), "response": round(resp_f, 3), "limit_px": limit}
    if resp_f < min_resp:
        return _fail(camera, limit, f"low_response:{resp_f:.3f}<{min_resp}", **metrics)
    if shift_px > limit:
        return _fail(camera, limit, f"drift_exceeded:{shift_px:.2f}>{limit}", **metrics)
    return _ok(camera, **metrics)


def _read_live_frame(live_source: Any, camera: str) -> tuple[Any, str | None]:
    try:
        if isinstance(live_source, dict):
            if camera not in live_source:
                raise KeyError(camera)
            val = live_source[camera]
            return (val.get("bgr") if isinstance(val, dict) else val), None
        if hasattr(live_source, "frame") and callable(live_source.frame):
            return live_source.frame(camera), None
        return None, f"unsupported_live_source:{type(live_source).__name__}"
    except (cell_camera_sources.CameraSourceError, KeyError) as exc:
        return None, f"camera_unavailable:{exc}"


def gate_bundle(
    reference_frames: dict[str, Any],
    live_source: Any,
    *,
    limits_px: dict[str, float] | None = None,
    rois: dict[str, tuple[int, int, int, int]] | None = None,
    min_response: float = 0.25,
    monitor_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Gate motion across all reference cameras; fail closed if any camera drifts or is unreadable."""
    if not isinstance(reference_frames, dict) or not reference_frames:
        return {"schema": SCHEMA, "verdict": "calibration_invalid", "allow_motion": False, "blocked_cameras": [], "cameras": {}, "reason": "empty_reference_frames"}

    results: dict[str, dict[str, Any]] = {}
    blocked: list[str] = []
    for raw_cam, ref_bgr in reference_frames.items():
        cam = str(raw_cam)
        limit, roi = (limits_px or {}).get(cam), (rois or {}).get(cam)
        live_bgr, capture_err = _read_live_frame(live_source, cam)
        if capture_err is not None:
            cam_res = _fail(cam, _resolve_limit(cam, limit), capture_err)
        else:
            cam_res = check_frame_drift(ref_bgr, live_bgr, roi=roi, camera=cam, max_shift_px=limit, min_response=min_response)
        results[cam] = cam_res
        if not cam_res["allow_motion"]:
            blocked.append(cam)
        if monitor_config is not None:
            dx, dy = float(cam_res.get("dx_px", 0.0)), float(cam_res.get("dy_px", 0.0))
            cell_cal_monitor.record_observation(
                monitor_config,
                site="drift_gate",
                map_sha=None,
                source="camera_drift_gate",
                raw_mm=[dx, dy],
                residual_mm=[dx, dy],
                accepted=cam_res["allow_motion"],
                reason=cam_res.get("reason"),
                extra={"camera": cam},
            )

    return {"schema": SCHEMA, "verdict": "ok" if not blocked else "calibration_invalid", "allow_motion": not blocked, "blocked_cameras": blocked, "cameras": results}
