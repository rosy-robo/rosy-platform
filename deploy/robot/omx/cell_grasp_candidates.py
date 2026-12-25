"""Grasp candidates from an object model: rosy.omx-object-model.v1 -> rosy.omx-grasp-candidates.v1 (stage 3 of the Track B flow).

Proposal only: pure Python plus numpy, no simulator, no arm access. The output always carries allow_direct_actuation=false and
needs_sim_verify=true; a later compute job (stage 4) checks the top candidates, and a real pick still goes through cell-job-api (D-793, D-911).
Reach is an injected callable reach_fn(x_m, y_m, z_m, yaw_deg) -> bool; planner_reach(plan) builds one from the cell's own grasp_planner IK
(the solver behind plan_pick). tools/sim is not shipped to the cell, so it is never imported. Without reach_fn, reach_ok is None
("reach_unchecked"), never true. Side approach has no cell-side IK, so only "top" candidates are made (approaches_supported says so).
"""
from __future__ import annotations

import math

import numpy as np

import cell_params as prm

SCHEMA_IN, SCHEMA_OUT = "rosy.omx-object-model.v1", "rosy.omx-grasp-candidates.v1"
CAD_TCP_M = 0.0741  # OMX-F v2.1 jaw TCP, CAD (tools/sim/omx_real2sim_findings.CAD_TCP_M)
PAD_THICK_MM, PAD_WIDTH_MM, PAD_BELOW_MM, PAD_ABOVE_MM = 8.0, 20.0, 10.0, 20.0  # finger pad box about the TCP (auto.finger_pad_mm = 20)
CYLINDER_STEP_DEG = 30.0
FRAME = "arm_mm"


def default_config(params=None) -> dict:
    """Jaw opening comes from the measured cell params: gripper.open_max opens about 68 mm (cell-params evidence 2026-10-30)."""
    g = lambda n: prm.get(params, n)  # noqa: E731
    open_mm = 30.0 + (g("gripper.open_max") - g("gripper.held_30mm")) * g("gripper.gap_mm_per_unit")
    return dict(jaw_open_max_mm=round(open_mm, 1), margin_mm=g("auto.min_jaw_margin_mm"), preferred_margin_mm=g("auto.jaw_margin_mm"),
                grasp_depth_mm=g("auto.grasp_depth_m") * 1000, min_tcp_above_base_mm=2.0, tcp_x_m=CAD_TCP_M,
                top_n=5, fixed_boxes_mm=None)  # fixed_boxes_mm: [[xmin,ymin,zmin,xmax,ymax,zmax],...] known cell fixtures; None = collision unchecked


def validate_object_model(d) -> list[str]:
    """Reasons this model cannot be planned from (the fields this module reads); an empty list means usable."""
    if not isinstance(d, dict):
        return ["not_a_dict"]
    bad = [] if d.get("schema") == SCHEMA_IN else ["schema"]
    if d.get("frame") != FRAME:
        bad.append("frame")
    if d.get("issues"):
        bad.append("model_has_issues")
    obb, hull = d.get("obb") or {}, d.get("hull_xy_mm") or []
    try:
        if not (len(obb["center_mm"]) == 3 and len(obb["size_mm"]) == 3 and math.isfinite(float(obb["yaw_deg"]))):
            bad.append("obb")
        if not all(math.isfinite(float(d[k])) for k in ("top_z_mm", "base_z_mm")) or d["top_z_mm"] <= d["base_z_mm"]:
            bad.append("heights")
    except (KeyError, TypeError, ValueError):
        bad.append("obb_or_heights")
    if len(hull) < 3 or any(len(p) != 2 for p in hull):
        bad.append("hull")
    if d.get("shape") not in ("box", "cylinder", "irregular"):
        bad.append("shape")
    return bad


def _wrap90(a: float) -> float:
    """(-90, 90]: a parallel jaw closes the same way turned 180 deg."""
    a = (a + 90.0) % 180.0 - 90.0
    return 90.0 if a == -90.0 else a


def _directions(model: dict) -> list[float]:
    """Closing directions (deg, mod 180): the OBB axes; cylinders every CYLINDER_STEP_DEG; irregular shapes also each hull edge's normal."""
    yaw = float(model["obb"]["yaw_deg"])
    dirs = [yaw, yaw + 90.0]
    if model["shape"] == "cylinder":
        dirs += [yaw + k * CYLINDER_STEP_DEG for k in range(1, int(180 / CYLINDER_STEP_DEG))]
    elif model["shape"] == "irregular":
        h = np.asarray(model["hull_xy_mm"], float)
        e = np.roll(h, -1, axis=0) - h
        dirs += [math.degrees(math.atan2(y, x)) + 90.0 for x, y in e if math.hypot(x, y) > 1e-6]
    out = {}
    for d in dirs:
        out.setdefault(round(d % 180.0, 1), d % 180.0)
    return [out[k] for k in sorted(out)]


def _pad_blocked(boxes, tcp, theta, jaw_mm) -> str | None:
    """The first fixed box the two finger pads overlap (axis-aligned bound of each pad), else None."""
    u, v = np.array([math.cos(theta), math.sin(theta)]), np.array([-math.sin(theta), math.cos(theta)])
    for side in (-1.0, 1.0):
        c = np.array(tcp[:2]) + side * u * (jaw_mm / 2 + PAD_THICK_MM / 2)
        ext = np.abs(u) * PAD_THICK_MM / 2 + np.abs(v) * PAD_WIDTH_MM / 2
        lo, hi = c - ext, c + ext
        for i, b in enumerate(boxes):
            if (lo[0] < b[3] and hi[0] > b[0] and lo[1] < b[4] and hi[1] > b[1] and tcp[2] - PAD_BELOW_MM < b[5] and tcp[2] + PAD_ABOVE_MM > b[2]):
                return f"fixed_box_{i}"
    return None


def planner_reach(plan: dict, reference_q5: float = 0.0):
    """reach_fn from the cell's grasp_planner.Planner (plan = the config's plan block): True when its tool-down IK solves and passes its FK check."""
    from grasp_planner import Planner

    planner = Planner(plan)

    def reach(x, y, z, yaw_deg) -> bool:
        try:
            planner.solve(x, y, z, yaw_deg, reference_q5)
            return True
        except SystemExit:  # Planner.solve reports an IK or FK failure this way
            return False

    return reach


def grasp_candidates(model: dict, config: dict | None = None, reach_fn=None) -> dict:
    """Ranked top-down parallel-jaw candidates for the object; config overrides default_config(); reach_fn as in the module doc (None = unchecked)."""
    cfg = {**default_config(), **(config or {})}
    out = dict(schema=SCHEMA_OUT, arm=(model or {}).get("arm") if isinstance(model, dict) else None, frame=FRAME, approaches_supported=["top"],
               allow_direct_actuation=False, needs_sim_verify=True, refused=False, refuse_reasons=[], candidates=[], rejected=[],
               source=(model or {}).get("source") if isinstance(model, dict) else None, config=cfg)
    out["refuse_reasons"] = validate_object_model(model)
    if out["refuse_reasons"]:
        out["refused"] = True
        return out
    top, base, conf = float(model["top_z_mm"]), float(model["base_z_mm"]), float(model.get("confidence", 0.0))
    z = max(top - cfg["grasp_depth_mm"], base + cfg["min_tcp_above_base_mm"])
    hull = np.asarray(model["hull_xy_mm"], float)
    for deg in _directions(model):
        th = math.radians(deg)
        u, v = np.array([math.cos(th), math.sin(th)]), np.array([-math.sin(th), math.cos(th)])
        pu, pv = hull @ u, hull @ v
        width = float(pu.max() - pu.min())
        tcp = [round(float((u * (pu.max() + pu.min()) / 2 + v * (pv.max() + pv.min()) / 2)[0]), 1),
               round(float((u * (pu.max() + pu.min()) / 2 + v * (pv.max() + pv.min()) / 2)[1]), 1), round(z, 1)]
        per_side = (cfg["jaw_open_max_mm"] - width) / 2
        yaw = round(_wrap90(deg - 90.0), 1)  # the Arm.reach yaw: the jaws close along yaw + 90
        c = dict(approach="top", tcp_mm=tcp, yaw_deg=yaw, close_dir_deg=round(deg, 1), jaw_width_mm=round(min(cfg["jaw_open_max_mm"], width + 2 * cfg["preferred_margin_mm"]), 1),
                 width_mm=round(width, 1), width_margin_mm=round(per_side, 1), reach_ok=None, collision_ok=None, score=0.0, reasons=[])
        if per_side < cfg["margin_mm"]:
            c["reasons"].append("width_beyond_jaw_opening")
            out["rejected"].append(c)
            continue
        if reach_fn is None:
            c["reasons"].append("reach_unchecked")
        else:
            c["reach_ok"] = bool(reach_fn(tcp[0] / 1000.0, tcp[1] / 1000.0, tcp[2] / 1000.0, yaw))
            if not c["reach_ok"]:
                c["reasons"].append("out_of_reach")
        if cfg["fixed_boxes_mm"] is None:
            c["reasons"].append("collision_unchecked")
        else:
            hit = _pad_blocked(cfg["fixed_boxes_mm"], tcp, th, c["jaw_width_mm"])
            c["collision_ok"] = hit is None
            if hit:
                c["reasons"].append("collision_" + hit)
        c["score"] = round(conf * (0.5 + 0.5 * min(per_side / cfg["preferred_margin_mm"], 1.0)), 4)
        (out["candidates"] if c["reach_ok"] is not False and c["collision_ok"] is not False else out["rejected"]).append(c)
    key = lambda c: (-c["score"], c["width_mm"], c["yaw_deg"])  # noqa: E731
    out["candidates"].sort(key=key)
    out["rejected"].sort(key=key)
    out["candidates"] = out["candidates"][: cfg["top_n"]]
    return out
