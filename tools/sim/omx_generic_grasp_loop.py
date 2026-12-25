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

import cell_attempt_record  # noqa: E402
import cell_camera_drift_gate  # noqa: E402
import cell_camera_sources  # noqa: E402
import cell_free_source  # noqa: E402
import cell_grasp_candidates  # noqa: E402
import omx_loop  # noqa: E402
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


def tool_yaw(close_dir_deg: float, offset_deg: float, base_yaw_deg: float) -> float:
    """Same convention as cell_pick_geom.grasp_yaw: the jaws close along tool yaw + offset, yaw and yaw + 180 are one grasp, take the one nearest the site yaw."""
    return round(base_yaw_deg + (close_dir_deg - offset_deg - base_yaw_deg + 90.0) % 180.0 - 90.0, 1)


def candidates_for_arm(model: dict, config: dict, anchor: str, reach_fn=None, top_n: int | None = None) -> dict:
    """Stage 3 with this arm's jaw-axis offset: grasp_candidates assumes offset 90 (yaw = close_dir - 90); re-express every yaw as plan_pick's tool yaw.
    shortcut: an unmeasured closing_axis_offset_deg is taken as 90 (theory), flagged offset_assumed; measure it with cell_jaw_axis."""
    measured = config.get("closing_axis_offset_deg")
    offset, base = float(90.0 if measured is None else measured), float(config.get("sites", {}).get(anchor, {}).get("yaw_deg", 0.0))
    inner = None if reach_fn is None else (lambda x, y, z, yaw: reach_fn(x, y, z, tool_yaw(yaw + 90.0, offset, base)))
    out = cell_grasp_candidates.grasp_candidates(model, {"top_n": top_n} if top_n else None, inner)
    for c in out["candidates"] + out["rejected"]:
        c["yaw_deg"] = tool_yaw(c["close_dir_deg"], offset, base)
    return {**out, "closing_axis_offset_deg": offset, "offset_assumed": measured is None, "site_yaw_deg": base}


def _verify_job(out_dir: Path, sha: str, caps_by_host) -> tuple[dict, list]:
    """Stage 4 as a job file only (D-793): never executed here; state waiting_for_host unless a probed host has every capability."""
    cmd = "MUJOCO_GL=egl python tools/sim/omx_two_arm_teacher.py validate plan --plan grasp_candidates.json --out verify"
    # shortcut: the teacher's plan input is a task JSON, a candidates-to-task adapter belongs with the GPU host PR; the job is waiting_for_host until then
    argv = [sys.executable, omx_loop.REMOTE_SIM, "--needs", "mujoco_egl,nvidia_gpu", "--sha", sha, "cmd", "--", cmd]
    job = omx_loop.compute_job("sim_verify", sha, [out_dir / "grasp_candidates.json"], argv, ["mujoco_egl", "nvidia_gpu"], ["verify/report.md"])
    placed = omx_loop.placed_job(job, caps_by_host or {})
    job["state"] = placed["state"]
    omx_loop.write_job(out_dir / "verify_job.json", job)
    return job, placed["hosts"]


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
    reach_fn=None,
    run_preflight: bool = True,
    caps_by_host=None,
    code_sha: str | None = None,
) -> dict:
    """Track B stages, proposal only: 1 drift gate -> 2 object model -> 3 grasp candidates -> 4 sim_verify job file -> 6 attempt record.

    reach_fn defaults to the cell planner's IK when config has a plan block. run_preflight keeps the legacy in-process virtual preflight
    (superseded by the stage 4 job; it needs no host but may import MuJoCo): False skips it and the proposal is ok once candidates exist."""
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
    model = fs.get("object_model")
    if not isinstance(model, dict) or model.get("issues"):
        return {"schema": PROPOSAL_SCHEMA, "ok": False, "stage": "object_model", "arm": arm, "drift_gate": drift_gate, "object_model": model,
                "reason": f"object model refused: {(model or {}).get('issues') or 'missing'}"}
    if reach_fn is None and config.get("plan"):
        reach_fn = cell_grasp_candidates.planner_reach(config["plan"])
    cands = candidates_for_arm(model, config, anchor, reach_fn)
    if not cands["candidates"]:
        return {"schema": PROPOSAL_SCHEMA, "ok": False, "stage": "grasp_candidates", "arm": arm, "drift_gate": drift_gate, "object_model": model,
                "grasp_candidates": cands, "reason": f"no grasp candidate: {cands['refuse_reasons'] or sorted({r for c in cands['rejected'] for r in c['reasons']})}"}
    job, hosts = None, []
    if out_dir is not None:
        _write_json(Path(out_dir) / "object_model.json", model)
        _write_json(Path(out_dir) / "grasp_candidates.json", cands)
        sha = code_sha or omx_loop.code_sha()
        if not sha.endswith("+dirty"):  # a host checks out this sha: a job from uncommitted tools/deploy code would verify other code
            job, hosts = _verify_job(Path(out_dir), sha, caps_by_host)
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
    ) if run_preflight else {"ok": True, "skipped": "superseded_by_verify_job", "backend": None}
    frames = {r: adapter.frame(r) for r in (adapter.roles() if hasattr(adapter, "roles") else ["top"])}
    record = cell_attempt_record.build(
        arm=arm, camera_digests={r: cell_attempt_record.digest(f.tobytes()) for r, f in frames.items()}, drift=drift_gate, object_model=model,
        candidates=cands, chosen=cands["candidates"][0], job=job, job_hosts=hosts, preflight_ok=bool(preflight["ok"]) if run_preflight else None)

    is_generic = bool(fs.get("object") == "generic_rigid")
    roles = list(adapter.roles()) if hasattr(adapter, "roles") else ["top"]
    proposal = {
        "schema": PROPOSAL_SCHEMA,
        "ok": bool(preflight["ok"]),
        "stage": ("ready" if run_preflight else "awaiting_verify") if preflight["ok"] else "preflight",
        "object_model": model,
        "grasp_candidates": cands,
        "chosen_candidate": cands["candidates"][0],
        "verify_job": job,
        "attempt_record": record,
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
            "sim_preflight_ok": bool(preflight["ok"]) and run_preflight,
            "sim_backend": preflight.get("backend"),
            "skill": "grasp",
        },
    }
    if out_dir is not None:
        _write_json(Path(out_dir) / "attempt_record.json", record)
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
