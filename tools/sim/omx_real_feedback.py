"""Real-attempt feedback ingest, sim DR widening, and fail-closed promotion gate for OMX."""
from __future__ import annotations

import argparse
from collections import Counter
import copy
import json
import math
from pathlib import Path
from typing import Any

SCHEMA = "rosy.omx-real-feedback.v1"
DEFAULT_DR: dict[str, Any] = {
    "xy_jitter_mm": 3.0,
    "z_jitter_mm": 2.0,
    "yaw_jitter_deg": 4.0,
    "zero_error_deg": 0.5,
    "servo_lag_s": 0.08,
    "friction_scale_range": [0.8, 1.2],
}
MAX_XY_MM, MAX_Z_MM, MAX_YAW_DEG = 15.0, 10.0, 15.0
MAX_ZERO_DEG, MAX_LAG_S, FRICTION_BOUNDS = 3.0, 0.35, (0.35, 1.8)
_OK_VALUES, _FAIL_VALUES = {"ok", "pass"}, {"fail", "failed", "refused"}


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _normalize_outcome(value: Any) -> str:
    if isinstance(value, bool):
        return "ok" if value else "fail"
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _OK_VALUES:
            return "ok"
        if norm in _FAIL_VALUES:
            return "fail"
    return "unknown"


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    idx = 0.9 * (len(xs) - 1)
    lo = int(idx)
    return float(xs[lo]) if lo + 1 >= len(xs) else float(xs[lo] + (idx - lo) * (xs[lo + 1] - xs[lo]))


def _as_floats(value: Any) -> list[float]:
    if _is_num(value):
        return [float(value)]
    if isinstance(value, (list, tuple)):
        return [float(v) for v in value if _is_num(v)]
    return []


def _summarize_twins(twin_reports: list[dict[str, Any]] | None) -> dict[str, Any]:
    rms_samples: list[float] = []
    lag_samples: list[float] = []
    camera_gaps: dict[str, dict[str, Any]] = {}
    reports = twin_reports or []
    for rep in reports:
        tracking = rep.get("tracking") or {}
        rms_vals = _as_floats((tracking.get("fitted") or {}).get("rms_deg")) or _as_floats((tracking.get("best") or {}).get("rms_deg"))
        if rms_vals:
            rms_samples.append(sum(rms_vals) / len(rms_vals))
        lag_samples.extend(_as_floats(tracking.get("real_lag_s")))
        for cam, view in (rep.get("view") or {}).items():
            if not isinstance(view, dict):
                continue
            entry = camera_gaps.setdefault(cam, {"max_median_px": 0.0, "any_outside": False})
            if _is_num(view.get("median_px")):
                entry["max_median_px"] = max(entry["max_median_px"], float(view["median_px"]))
            if view.get("within") is False:
                entry["any_outside"] = True
    return {
        "twin_count": len(reports),
        "mean_joint_rms_deg": (sum(rms_samples) / len(rms_samples)) if rms_samples else None,
        "max_real_lag_s": max(lag_samples) if lag_samples else None,
        "camera_gaps": camera_gaps,
    }


def ingest_real_outcomes(attempts: list[dict[str, Any]], *, twin_reports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Normalize real attempt outcomes, wrist errors, False Greens, and twin.json metrics."""
    counts: Counter[str] = Counter()
    fail_classes: Counter[str] = Counter()
    false_green_count = generic_rigid_count = 0
    xy_errs: list[float] = []
    z_errs: list[float] = []
    yaw_errs: list[float] = []

    for row in attempts:
        norm = _normalize_outcome(row.get("outcome"))
        counts[norm] += 1
        if norm == "fail":
            pf = row.get("sim_preflight")
            if isinstance(pf, dict) and pf.get("ok") is True:
                false_green_count += 1
            fc = row.get("fail_class") or row.get("failure_class") or row.get("why")
            if fc:
                fail_classes[str(fc)] += 1
        if row.get("generic_rigid") is True or any(row.get(k) == "generic_rigid" for k in ("mode", "grasp_mode", "target_type")):
            generic_rigid_count += 1

        wa = row.get("wrist_align")
        if isinstance(wa, dict) and ("dx_mm" in wa or "dy_mm" in wa):
            xy_errs.append(math.hypot(float(wa.get("dx_mm", 0.0)), float(wa.get("dy_mm", 0.0))))
        elif row.get("xy_error_mm") is not None:
            xy_errs.append(abs(float(row["xy_error_mm"])))
        if row.get("z_error_mm") is not None:
            z_errs.append(abs(float(row["z_error_mm"])))
        if row.get("yaw_error_deg") is not None:
            yaw_errs.append(abs(float(row["yaw_error_deg"])))

    ok_n, fail_n = counts["ok"], counts["fail"]
    decided = ok_n + fail_n
    return {
        "total": len(attempts),
        "ok": ok_n,
        "fail": fail_n,
        "unknown": counts["unknown"],
        "success_rate": (ok_n / decided) if decided > 0 else 0.0,
        "false_green_count": false_green_count,
        "fail_classes": dict(fail_classes),
        "generic_rigid_count": generic_rigid_count,
        "xy_err_p90_mm": _p90(xy_errs),
        "z_err_p90_mm": _p90(z_errs),
        "yaw_err_p90_deg": _p90(yaw_errs),
        **_summarize_twins(twin_reports),
    }


def _widen_scalar(base: float, measured: float | None, ceiling: float, scale: float = 1.0, bump: float = 0.0) -> float:
    target = (base + bump) if measured is None else (measured * scale + bump)
    return round(min(ceiling, max(base, target)), 4)


def propose_sim_updates(summary: dict[str, Any], *, base_dr: dict[str, Any] | None = None) -> dict[str, Any]:
    """Propose clamped sim DR updates and fail-closed promotion advice from an ingested summary."""
    dr_base = copy.deepcopy(DEFAULT_DR)
    if base_dr:
        for k, v in base_dr.items():
            dr_base[k] = list(v) if isinstance(v, list) else v
    dr_next = copy.deepcopy(dr_base)
    fail_classes = summary.get("fail_classes") or {}

    dr_next["xy_jitter_mm"] = _widen_scalar(float(dr_base["xy_jitter_mm"]), summary.get("xy_err_p90_mm"), MAX_XY_MM, 1.25)
    z_bump = 1.5 if "shallow_z" in fail_classes else 0.0
    dr_next["z_jitter_mm"] = _widen_scalar(float(dr_base["z_jitter_mm"]), summary.get("z_err_p90_mm"), MAX_Z_MM, 1.25, z_bump)
    dr_next["yaw_jitter_deg"] = _widen_scalar(float(dr_base["yaw_jitter_deg"]), summary.get("yaw_err_p90_deg"), MAX_YAW_DEG, 1.25)
    dr_next["servo_lag_s"] = _widen_scalar(float(dr_base["servo_lag_s"]), summary.get("max_real_lag_s"), MAX_LAG_S)
    dr_next["zero_error_deg"] = _widen_scalar(float(dr_base["zero_error_deg"]), summary.get("mean_joint_rms_deg"), MAX_ZERO_DEG)

    lo, hi = [float(x) for x in dr_base["friction_scale_range"]]
    if "slip_or_drop" in fail_classes or "drop" in fail_classes:
        lo = max(FRICTION_BOUNDS[0], lo - 0.15)
    lo = max(FRICTION_BOUNDS[0], min(FRICTION_BOUNDS[1], lo))
    hi = max(lo, min(FRICTION_BOUNDS[1], hi))
    dr_next["friction_scale_range"] = [round(lo, 4), round(hi, 4)]

    camera_gaps = summary.get("camera_gaps") or {}
    camera_recal_required = any(bool(v.get("any_outside")) for v in camera_gaps.values()) or ("camera_drift" in fail_classes)
    promote_allowed = bool(summary.get("false_green_count", 0) == 0 and summary.get("total", 0) >= 3 and not camera_recal_required)

    next_actions: list[str] = []
    if camera_recal_required:
        next_actions.append("recalibrate_camera")
    if summary.get("false_green_count", 0) > 0:
        next_actions.append("investigate_false_green")
    if dr_next != dr_base:
        next_actions.append("widen_sim_dr")
    if summary.get("total", 0) < 3:
        next_actions.append("collect_more_real_episodes")
    if promote_allowed:
        next_actions.append("ready_for_policy_mix")

    return {
        "schema": SCHEMA,
        "dr_next": dr_next,
        "camera_recal_required": camera_recal_required,
        "promote_allowed": promote_allowed,
        "next_actions": next_actions,
        "summary": summary,
    }


def evaluate_promotion_gate(
    base_metrics: dict[str, Any],
    cand_metrics: dict[str, Any],
    *,
    min_episodes: int = 3,
    max_rms_regression_deg: float = 0.25,
    require_rms: bool = True,
) -> dict[str, Any]:
    """Fail-closed promotion gate checking episode count, False Greens, success, RMS, and camera drift."""
    episodes = cand_metrics.get("episodes", cand_metrics.get("total", 0))
    fg = cand_metrics.get("false_green_count", 0)
    base_sr, cand_sr = base_metrics.get("success_rate"), cand_metrics.get("success_rate")
    base_rms, cand_rms = base_metrics.get("mean_rms_deg"), cand_metrics.get("mean_rms_deg")
    rms_ok = True if not _is_num(base_rms) else ((not require_rms) if not _is_num(cand_rms) else cand_rms <= base_rms + max_rms_regression_deg)
    checks = {
        "min_episodes": _is_num(episodes) and episodes >= min_episodes,
        "no_false_green": _is_num(fg) and fg == 0,
        "success_rate": _is_num(base_sr) and _is_num(cand_sr) and cand_sr >= base_sr,
        "rms_regression": rms_ok,
        "camera_drift_ok": cand_metrics.get("camera_drift_ok", True) is True,
    }
    promote = all(checks.values())
    reason = "ok" if promote else "failed_checks: " + ", ".join(k for k, v in checks.items() if not v)
    return {"schema": SCHEMA, "promote": promote, "reason": reason, "checks": checks}


def _load_attempts(path: Path) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        return []
    try:
        doc = json.loads(text)
    except ValueError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(doc, dict):
        return list(doc["attempts"]) if isinstance(doc.get("attempts"), list) else [doc]
    return list(doc)


def _load_twin_reports(twin_dirs: Any) -> list[dict[str, Any]]:
    if not twin_dirs:
        return []
    dirs = [twin_dirs] if isinstance(twin_dirs, (str, Path)) else list(twin_dirs)
    return [json.loads(p.read_text(encoding="utf-8")) for d in dirs for p in sorted(Path(d).rglob("twin.json"))]


def run_feedback_cycle(attempts_path: Path, *, twin_dirs: Any = None, base_dr: dict[str, Any] | None = None, out_dir: Path | None = None) -> dict[str, Any]:
    """Load real attempts + twin.json reports, propose sim DR updates, and optionally write outputs."""
    summary = ingest_real_outcomes(_load_attempts(Path(attempts_path)), twin_reports=_load_twin_reports(twin_dirs))
    report = propose_sim_updates(summary, base_dr=base_dr)
    if out_dir is not None:
        dest = Path(out_dir)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "feedback_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (dest / "dr_next.json").write_text(json.dumps(report["dr_next"], indent=2), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest OMX real attempt logs and propose sim DR updates.")
    parser.add_argument("attempts", type=Path, help="Path to real attempts .jsonl or .json")
    parser.add_argument("--twin-dir", action="append", default=None, help="Directory containing twin.json files")
    parser.add_argument("--base-dr", type=Path, default=None, help="Optional JSON file with baseline DR parameters")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory to write feedback_report.json and dr_next.json")
    args = parser.parse_args(argv)
    base_dr = json.loads(args.base_dr.read_text(encoding="utf-8")) if args.base_dr else None
    print(json.dumps(run_feedback_cycle(args.attempts, twin_dirs=args.twin_dir, base_dr=base_dr, out_dir=args.out_dir), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
