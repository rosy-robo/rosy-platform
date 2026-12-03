#!/usr/bin/env python3
"""Generic rigid-object model from a depth height grid: rosy.omx-object-model.v1 (proposal data only, no motion).

The object is whatever stands above the support surface in the grid (largest connected region, small holes filled).
Its footprint outline is mapped to arm millimetres at the top height (the silhouette the camera sees), and gives the
oriented box (minimum-area rectangle of the convex hull), top and base z, a shape class and a confidence. Anything
doubtful goes into `issues`; a consumer must refuse to plan while `issues` is non-empty. The catalogue is a prior only.
Frame: the arm-base millimetres cell_objects and cell_free_source already measure in.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

SCHEMA = "rosy.omx-object-model.v1"
MIN_HEIGHT_MM = 8.0      # above the surface: the D435 noise is 2-4 mm (cell_free_source FRAME_SPREAD_MM)
MIN_POINTS = 40          # depth points on the object
MAX_HOLES = 0.35         # no-return share of the object's filled region
MAX_HEIGHT_MM = 250.0    # taller than the arm's reach window is a mis-segmentation, not an object
BOX_FILL, CYL_FILL, CYL_CIRC, SOLID_MIN = 0.92, (0.72, 0.84), 0.90, 0.88  # shape class limits; shortcut: constants, tune on real depth


def _refuse(issues, **base):
    return {"schema": SCHEMA, "points": 0, "obb": None, "top_z_mm": None, "base_z_mm": base.get("surface_z_mm"), "hull_xy_mm": [],
            "shape": "irregular", "confidence": 0.0, "catalog_match": base.get("catalog_match"), "issues": list(issues),
            "arm": base.get("arm", ""), "frame": "arm_mm", "source": base["source"]}


def _largest(mask):
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    if n < 2:
        return None
    return labels == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))


def _wrap(deg):
    """Axis direction into (-90, 90]."""
    d = (deg + 90.0) % 180.0 - 90.0
    return 90.0 if d == -90.0 else d


def object_model(heights, px_to_mm, surface_z_mm, *, origin=(0, 0), step=1, arm="", camera="top", observation_id=None,
                 calibration_digest=None, catalog_match=None, min_height_mm=MIN_HEIGHT_MM):
    """heights: (H, W) mm above the support surface, NaN where depth gave no return. Grid cell (r, c) is the colour
    pixel (origin[0] + c * step, origin[1] + r * step). px_to_mm(points_px (N, 2), z_m) -> arm mm (N, 2), the existing
    pixel -> arm map with parallax. Returns the object-model.v1 dict (never raises on a bad scene: it lists issues)."""
    src = {"observation_id": observation_id, "calibration_digest": calibration_digest, "camera": camera}
    base = {"arm": arm, "source": src, "surface_z_mm": float(surface_z_mm), "catalog_match": catalog_match}
    h = np.asarray(heights, float)
    valid = np.isfinite(h)
    if valid.sum() == 0:
        return _refuse(["no_depth_returns"], **base)
    if np.percentile(h[valid], 95) < -min_height_mm:
        return _refuse(["height_below_floor"], **base)
    seed = _largest(valid & (h >= min_height_mm))
    if seed is None:
        return _refuse(["no_object_above_surface"], **base)
    issues = []
    if seed[0].any() or seed[-1].any() or seed[:, 0].any() or seed[:, -1].any():
        issues.append("touches_roi_border")
    # holes (no depth return) inside the object: close them for the outline, count them for the verdict
    cnts, _ = cv2.findContours(cv2.morphologyEx(seed.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)),
                               cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    filled = np.zeros(h.shape, np.uint8)
    cv2.fillPoly(filled, [max(cnts, key=cv2.contourArea)], 1)
    filled = filled.astype(bool)
    kept = filled & valid & (h >= min_height_mm)
    n = int(kept.sum())
    holes = float((filled & ~valid).sum() / filled.sum())
    if n < MIN_POINTS:
        issues.append("too_few_points")
    if holes > MAX_HOLES:
        issues.append("too_many_holes")
    z = h[kept]
    top = float(np.median(z[z >= np.percentile(z, 85)])) if n else 0.0
    if top > MAX_HEIGHT_MM:
        issues.append("height_implausible")
    rows, cols = np.nonzero(filled)
    corner = np.array([[-.5, -.5], [.5, -.5], [.5, .5], [-.5, .5]])
    cpx = ((np.c_[cols, rows][:, None, :] + corner) * step + np.asarray(origin, float)).reshape(-1, 2)  # pixel corners: the outline covers whole pixels
    hull_px = cv2.convexHull(cpx.astype(np.float32)).reshape(-1, 2).astype(float)
    top_z = float(surface_z_mm) + top
    # The camera also sees side walls. Each outline pixel is back-projected at its own measured height (2 mm bins), so a
    # wall pixel lands on the real edge instead of outside it (2026-12-04 CI: 6-10 mm too big when all used the top height).
    edge, _ = cv2.findContours(filled.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    ec = max(edge, key=cv2.contourArea).reshape(-1, 2)
    ez = np.where(np.isfinite(h[ec[:, 1], ec[:, 0]]), h[ec[:, 1], ec[:, 0]], top)
    ez = np.clip(np.round(ez / 2.0) * 2.0, 0.0, top)
    epx = ((ec[:, None, :] + corner) * step + np.asarray(origin, float)).reshape(-1, 2)
    ezz = np.repeat(ez, 4)
    mm = np.empty_like(epx)
    for zb in np.unique(ezz):
        sel = ezz == zb
        mm[sel] = np.asarray(px_to_mm(epx[sel], (float(surface_z_mm) + float(zb)) / 1000.0), float).reshape(-1, 2)
    hull = cv2.convexHull(mm.astype(np.float32)).reshape(-1, 2).astype(float)
    if len(hull) < 3 or not np.isfinite(hull).all():
        return _refuse(issues + ["footprint_degenerate"], **base)
    area = 0.5 * float(np.dot(hull[:, 0], np.roll(hull[:, 1], -1)) - np.dot(hull[:, 1], np.roll(hull[:, 0], -1)))
    if area < 0:  # counter-clockwise in the arm XY plane
        hull, area = hull[::-1], -area
    rect = cv2.minAreaRect(hull.astype(np.float32))
    (cx, cy), box = rect[0], cv2.boxPoints(rect).astype(float)
    e0, e1 = box[1] - box[0], box[2] - box[1]
    long_e, a, b = (e0, np.hypot(*e0), np.hypot(*e1)) if np.hypot(*e0) >= np.hypot(*e1) else (e1, np.hypot(*e1), np.hypot(*e0))
    yaw = _wrap(math.degrees(math.atan2(long_e[1], long_e[0])))
    peri = float(np.sum(np.hypot(*(np.roll(hull, -1, axis=0) - hull).T)))
    fill, circ = area / max(a * b, 1e-9), 4.0 * math.pi * area / max(peri * peri, 1e-9)
    hull_px_area = float(cv2.contourArea(hull_px.astype(np.float32)))
    solidity = float(filled.sum()) * step * step / max(hull_px_area, 1e-9)
    if solidity < SOLID_MIN:
        shape = "irregular"
    elif fill >= BOX_FILL:
        shape = "box"
    elif a / max(b, 1e-9) < 1.2 and CYL_FILL[0] <= fill <= CYL_FILL[1] and circ >= CYL_CIRC:
        shape = "cylinder"
    else:
        shape = "irregular"
    conf = min(1.0, n / 300.0) * (1.0 - holes) * (0.5 + 0.5 * min(1.0, max(0.0, (solidity - 0.5) / 0.5)))
    if issues:
        conf = min(conf, 0.3)
    return {
        "schema": SCHEMA, "arm": arm, "frame": "arm_mm", "source": src, "points": n,
        "obb": {"center_mm": [round(float(cx), 1), round(float(cy), 1), round(float(surface_z_mm) + top / 2.0, 1)],
                "size_mm": [round(float(a), 1), round(float(b), 1), round(top, 1)], "yaw_deg": round(yaw, 1)},
        "top_z_mm": round(top_z, 1), "base_z_mm": round(float(surface_z_mm), 1),
        "hull_xy_mm": [[round(float(x), 1), round(float(y), 1)] for x, y in hull],
        "shape": shape, "confidence": round(float(conf), 2), "catalog_match": catalog_match, "issues": issues,
    }


def validate_object_model(d) -> list[str]:
    """Structural problems of an object-model.v1 dict (empty list = well formed). A model with issues may lack geometry."""
    if not isinstance(d, dict):
        return ["not a dict"]
    bad = []
    if d.get("schema") != SCHEMA:
        bad.append(f"schema is not {SCHEMA}")
    if d.get("frame") != "arm_mm":
        bad.append("frame is not arm_mm")
    if not isinstance(d.get("arm"), str):
        bad.append("arm is not a string")
    src = d.get("source")
    if not isinstance(src, dict) or not isinstance(src.get("camera"), str) or not {"observation_id", "calibration_digest"} <= set(src):
        bad.append("source needs observation_id, calibration_digest, camera")
    if not isinstance(d.get("points"), int) or d["points"] < 0:
        bad.append("points is not a non-negative int")
    if d.get("shape") not in ("box", "cylinder", "irregular"):
        bad.append("shape is not box, cylinder or irregular")
    c = d.get("confidence")
    if not isinstance(c, (int, float)) or not 0.0 <= c <= 1.0:
        bad.append("confidence is not in 0..1")
    if not isinstance(d.get("issues"), list) or not all(isinstance(i, str) for i in d["issues"]):
        bad.append("issues is not a list of strings")
    if d.get("catalog_match") is not None and not isinstance(d["catalog_match"], str):
        bad.append("catalog_match is not a string or null")
    if isinstance(d.get("issues"), list) and d["issues"]:
        return bad  # a refused scene carries no geometry
    obb = d.get("obb")
    try:
        (x, y, z), (ln, wd, ht), yaw = obb["center_mm"], obb["size_mm"], obb["yaw_deg"]
        nums = [x, y, z, ln, wd, ht, yaw, d["top_z_mm"], d["base_z_mm"]]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in nums):
            bad.append("obb/top_z_mm/base_z_mm hold a non-finite number")
        elif ln < wd or min(ln, wd, ht) <= 0 or not -90.0 < yaw <= 90.0 or d["top_z_mm"] <= d["base_z_mm"]:
            bad.append("obb needs length >= width > 0, height > 0, yaw in (-90, 90], top_z above base_z")
    except (TypeError, KeyError, ValueError):
        bad.append("obb needs center_mm [3], size_mm [3], yaw_deg, plus top_z_mm and base_z_mm")
    hull = d.get("hull_xy_mm")
    if not isinstance(hull, list) or len(hull) < 3 or not all(isinstance(p, (list, tuple)) and len(p) == 2 for p in hull):
        bad.append("hull_xy_mm needs at least 3 [x, y] points")
    return bad
