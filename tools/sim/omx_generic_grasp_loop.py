#!/usr/bin/env python3
"""Read-only Real2Sim generic grasp planning, virtual pre-flight, and post-attempt feedback loop."""
from __future__ import annotations

import inspect
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = Path(__file__).resolve().parent
OMX_DIR = ROOT / "deploy/robot/omx"
for _p in (SIM_DIR, OMX_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cell_camera_drift_gate  # noqa: E402
import cell_camera_sources  # noqa: E402
import cell_free_source  # noqa: E402
import omx_real_feedback  # noqa: E402
import omx_sim_real_mirror  # noqa: E402

PROPOSAL_SCHEMA = "rosy.omx-generic-grasp-proposal.v1"
DATASET_SCHEMA = "rosy.omx-policy-mix-record.v1"


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "tolist"):
        return obj.tolist()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=_json_default), encoding="utf-8")


def _normalize_adapter(sources: Any) -> Any:
    if isinstance(sources, dict):
        return cell_camera_sources.SourceCellAdapter(sources)
    if callable(getattr(sources, "frame", None)):
        return sources
    raise TypeError("sources must be a dict or an adapter providing .frame and .roles")


def run_plan_and_preflight(
    sources,
    *,
    reference_frames=None,
    config: dict,
    calibration: dict,
    anchor: str,
    roi,
    catalog: list,
    arm: str = "arm_a",
    preset: str | None = None,
    drift_limits_px=None,
    out_dir=None,
) -> dict:
    """Run drift gate, depth+vision object measurement, and virtual sim pre-flight; never commands hardware."""
    adapter = _normalize_adapter(sources)

    drift_gate = None
    if reference_frames is not None:
        drift_gate = cell_camera_drift_gate.gate_bundle(
            reference_frames, adapter, limits_px=drift_limits_px
        )
        if not drift_gate["allow_motion"]:
            return {
                "schema": PROPOSAL_SCHEMA,
                "ok": False,
                "stage": "drift_gate",
                "verdict": "calibration_invalid",
                "arm": arm,
                "drift_gate": drift_gate,
                "reason": f"camera drift blocked: {drift_gate['blocked_cameras']}",
            }

    cfg = {**config, "allow_generic_rigid": config.get("allow_generic_rigid", True)}
    out: dict[str, Any] = {}
    _, _, _, err = cell_free_source.prepare(adapter, cfg, calibration, anchor, roi, catalog, out)
    if err:
        return {
            "schema": PROPOSAL_SCHEMA,
            "ok": False,
            "stage": "measure",
            "arm": arm,
            "drift_gate": drift_gate,
            "free_source": out.get("free_source"),
            "reason": err,
        }

    fs = out["free_source"]
    ad_hoc_obj = fs.get("ad_hoc_object") or {
        "id": fs.get("object") or "target",
        "centre_mm": fs["centre_mm"],
        "size_mm": fs["size_mm"],
        "height_mm": fs["top_above_anchor_mm"],
        "top_z_m": fs["top_z_m"],
        "yaw_deg": fs["long_axis_deg"],
    }
    top_bgr = adapter.frame("top")
    preflight = omx_sim_real_mirror.preflight_ad_hoc_grasp(
        ad_hoc_obj,
        arm=arm,
        preset=preset or omx_sim_real_mirror.PRESET,
        top_frame=top_bgr,
        out_dir=out_dir,
    )

    is_generic = bool(fs.get("object") == "generic_rigid")
    roles = list(adapter.roles()) if hasattr(adapter, "roles") else ["top"]
    proposal = {
        "schema": PROPOSAL_SCHEMA,
        "ok": bool(preflight["ok"]),
        "stage": "ready" if preflight["ok"] else "preflight",
        "arm": arm,
        "drift_gate": drift_gate,
        "free_source": fs,
        "ad_hoc_object": ad_hoc_obj,
        "preflight": preflight,
        "wrist_mode": "foreground" if is_generic else "hsv",
        "policy_dataset_record": {
            "schema": DATASET_SCHEMA,
            "domain": "real",
            "arm": arm,
            "cameras": roles,
            "object_id": fs.get("object"),
            "generic_rigid": is_generic,
            "ad_hoc_object": ad_hoc_obj,
            "sim_preflight_ok": bool(preflight["ok"]),
            "sim_backend": preflight.get("backend"),
            "skill": "grasp",
        },
    }
    if out_dir is not None:
        _write_json(Path(out_dir) / "proposal.json", proposal)
    return proposal


def run_post_attempt_feedback(
    attempts: list[dict],
    *,
    twin_reports=None,
    base_dr=None,
    base_metrics=None,
    cand_metrics=None,
    out_dir=None,
) -> dict:
    """Ingest real outcomes, propose sim DR updates, and optionally evaluate promotion gate."""
    summary = omx_real_feedback.ingest_real_outcomes(attempts, twin_reports=twin_reports)
    report = omx_real_feedback.propose_sim_updates(summary, base_dr=base_dr)
    dr_next = report["dr_next"] if isinstance(report, dict) and "dr_next" in report else report
    promo = None
    if base_metrics is not None and cand_metrics is not None:
        gate_fn = omx_real_feedback.evaluate_promotion_gate
        params = inspect.signature(gate_fn).parameters
        kwargs = {}
        for key in ("feedback_report", "report", "feedback"):
            if key in params:
                kwargs[key] = report
                break
        promo = gate_fn(base_metrics, cand_metrics, **kwargs)
    if out_dir is not None:
        out_path = Path(out_dir)
        _write_json(out_path / "feedback_report.json", report)
        _write_json(out_path / "dr_next.json", dr_next)
    return {"report": report, **({"promotion": promo} if promo is not None else {})}
