#!/usr/bin/env python3
"""Continuous speed/parameter audit, deterministic host benchmark, gate, export, and rollback CLI."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any


REPO_ROOT_DEFAULT = Path(__file__).resolve().parents[1]


@contextmanager
def _sys_paths(*dirs: Path):
    added = [str(d) for d in dirs if str(d) not in sys.path]
    for path in added:
        sys.path.insert(0, path)
    try:
        yield
    finally:
        for path in added:
            if path in sys.path:
                sys.path.remove(path)


def _load_registry(repo_root: Path):
    with _sys_paths(repo_root / "contracts/foundation"):
        from core_common import speed_registry
        return speed_registry


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _integrate_speed_profile(rows: list[list[float]], length_m: float, fallback_mps: float) -> float:
    if not rows or length_m <= 0:
        return 0.0
    total_t = 0.0
    for idx, (s0, v0) in enumerate(rows):
        s1 = rows[idx + 1][0] if idx + 1 < len(rows) else length_m
        ds = max(0.0, s1 - s0)
        if ds <= 0:
            continue
        v1 = rows[idx + 1][1] if idx + 1 < len(rows) else v0
        v_eff = max(0.01, (v0 + v1) * 0.5) if (v0 > 0 or v1 > 0) else max(0.01, fallback_mps)
        total_t += ds / v_eff
    return total_t


def _bench_fleet(repo_root: Path, values: dict[str, Any]) -> dict[str, float]:
    import inspect

    with _sys_paths(repo_root / "contracts/foundation", repo_root / "operations/fleet"):
        from fleet import speed_table as speed_table_mod
        from fleet.lane_progress import follower_speed
        from fleet.site_map import SiteMap
        from fleet.speed_table import CurveCap, speed_table

        r = 0.135
        arc = [[1.2 + r * math.sin(a), -r * math.cos(a)] for a in (math.pi * k / 12 for k in range(13))]
        site = SiteMap.model_validate({
            "schema": "rosy.site_map/1", "map_id": "bench_track",
            "places": [{"id": "A", "name": "A", "x": 0.0, "y": -r, "kind": "stop"},
                       {"id": "P", "name": "P", "x": 0.6, "y": -r, "kind": "stop"},
                       {"id": "S_curve", "name": "S_curve", "x": 1.2, "y": -r},
                       {"id": "B", "name": "B", "x": 1.2, "y": r, "kind": "stop"}],
            "edges": [{"id": "straight", "from": "A", "to": "S_curve", "polyline": [[0.0, -r], [1.2, -r]],
                       "direction": "one_way", "width_m": 0.14,
                       "speed_cap_mps": float(values["core.safety.fleet_linear"])},
                      {"id": "uturn", "from": "S_curve", "to": "B", "polyline": arc,
                       "direction": "one_way", "width_m": 0.14,
                       "speed_cap_mps": float(values["core.safety.fleet_linear"])}],
        })
        segs = [("straight", True, 0.0, 1.2), ("uturn", True, 0.0, math.pi * r)]
        curve_caps = (CurveCap(0.30, min(0.08, float(values["nav2.FollowPath.regulated_linear_scaling_min_speed"]) + 0.03)),)
        kin_kw = {
            "decel_mps2": float(values["fleet.speed_table.DECEL_MPS2"]),
            "accel_mps2": float(values["fleet.speed_table.ACCEL_MPS2"]),
            "stripe_half_m": float(values["fleet.speed_table.STRIPE_HALF_M"]),
            "stripe_mps": float(values["fleet.speed_table.STRIPE_MPS"]),
        }
        has_kwargs = "decel_mps2" in inspect.signature(speed_table).parameters
        saved = {attr: getattr(speed_table_mod, attr) for attr in ("DECEL_MPS2", "ACCEL_MPS2", "STRIPE_HALF_M", "STRIPE_MPS")}
        try:
            call_kw = kin_kw if has_kwargs else {}
            if not has_kwargs:
                speed_table_mod.DECEL_MPS2 = kin_kw["decel_mps2"]
                speed_table_mod.ACCEL_MPS2 = kin_kw["accel_mps2"]
                speed_table_mod.STRIPE_HALF_M = kin_kw["stripe_half_m"]
                speed_table_mod.STRIPE_MPS = kin_kw["stripe_mps"]
            single = speed_table(site, segs, curve_caps=curve_caps, start_mps=0.0, stop_at_end=True,
                                 stop_place_ids={"B"}, **call_kw)
            repeat = speed_table(site, segs, curve_caps=curve_caps, start_mps=math.inf, stop_at_end=False,
                                 stop_place_ids=set(), **call_kw)
        finally:
            if not has_kwargs:
                for attr, orig in saved.items():
                    setattr(speed_table_mod, attr, orig)
        t_single = _integrate_speed_profile(single["rows"], single["length_m"], 0.05)
        t_repeat = _integrate_speed_profile(repeat["rows"], repeat["length_m"], 0.05)
        gap_speed = follower_speed(0.0, 0.35, float(values["core.safety.fleet_linear"]),
                                   target=float(values["fleet.lane_progress.TARGET_GAP_M"]))
        return {
            "fleet_single_lap_s": round(t_single, 4),
            "fleet_repeat_lap_s": round(t_repeat, 4),
            "fleet_single_avg_mps": round(single["length_m"] / max(t_single, 1e-6), 4),
            "fleet_platoon_gap035_mps": round(gap_speed, 4),
        }


def _bench_omx(repo_root: Path, values: dict[str, Any]) -> dict[str, float]:
    with _sys_paths(repo_root / "middleware/devices/omx/adapter"):
        from omx_adapter.motion_profile import flow

        waypoints = [
            [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            [0.0, -8.0, 4.0, 0.0, 0.0, 0.0],
            [18.0, -14.0, -8.0, 2.0, 0.0, 0.0],
            [18.0, -4.0, -2.0, 0.0, 0.0, 0.0],
        ]
        fps = 30
        dt = 1.0 / fps
        vmax = float(values["omx.chunk_library.GUARD_UNITS_PER_S"]) * 0.85
        amax = float(values["omx.motion_profile.GUARD_ACCEL_UNITS_S2"])
        all_frames = flow(waypoints, fps=fps, vmax=vmax, blend=[False, True, True], blend_s=0.15, amax=amax)
        peak_vel = 0.0
        for p, q in zip(all_frames, all_frames[1:]):
            step = max(abs(x - y) for x, y in zip(p[:5], q[:5])) / dt
            peak_vel = max(peak_vel, step)
        fold_overhead_s = 1.5 if int(values["omx.cell_params.auto.fold_before_transport"]) else 0.0
        settle_s = int(values["omx.cell_params.policy.hold_frames"]) * dt
        total_s = len(all_frames) * dt + settle_s + fold_overhead_s
        return {
            "omx_cycle_s": round(total_s, 4),
            "omx_peak_vel_units_s": round(peak_vel, 4),
            "omx_vel_within_guard": 1.0 if peak_vel <= float(values["omx.chunk_library.GUARD_UNITS_PER_S"]) + 1e-6 else 0.0,
        }


def _bench_core_safety(repo_root: Path, values: dict[str, Any]) -> dict[str, float]:
    with _sys_paths(repo_root / "contracts/foundation", repo_root / "middleware/core/services"):
        from core_features.safety.limits import BatteryPolicy, SpeedLimits
        from core_features.safety.manager import SafetyManager

        limits = SpeedLimits(
            max_linear=float(values["core.navigation.max_linear_velocity"]),
            max_angular=float(values["core.navigation.max_angular_velocity"]),
            manual_linear=float(values["core.safety.manual_linear"]),
            manual_angular=float(values["core.safety.manual_angular"]),
            fleet_linear=float(values["core.safety.fleet_linear"]),
            fleet_angular=float(values["core.safety.fleet_angular"]),
        )
        safety = SafetyManager(limits, BatteryPolicy())
        lin_m, ang_m = safety.clip(5.0, 5.0, "manual")
        lin_f, ang_f = safety.clip(5.0, 5.0, "fleet")
        return {
            "core_clip_manual_linear": round(lin_m, 4),
            "core_clip_manual_angular": round(ang_m, 4),
            "core_clip_fleet_linear": round(lin_f, 4),
            "core_clip_fleet_angular": round(ang_f, 4),
        }


def run_bench(repo_root: Path, values: dict[str, Any]) -> dict[str, float]:
    metrics: dict[str, float] = {}
    metrics.update(_bench_fleet(repo_root, values))
    metrics.update(_bench_omx(repo_root, values))
    metrics.update(_bench_core_safety(repo_root, values))
    return metrics


def run_gate(repo_root: Path, candidate_data: dict[str, Any], max_regression_pct: float = 5.0) -> dict[str, Any]:
    reg = _load_registry(repo_root)
    audit = reg.audit_repo(repo_root)
    if not audit["ok"]:
        raise ValueError(f"baseline repo audit failed: {audit['violations']}")
    validated = reg.validate_candidate(repo_root, candidate_data)
    base_metrics = run_bench(repo_root, audit["values"])
    cand_metrics = run_bench(repo_root, validated["values"])
    regressions: list[str] = []
    if cand_metrics["omx_vel_within_guard"] < 1.0:
        regressions.append("omx_peak_vel_units_s exceeded GUARD_UNITS_PER_S")
    for metric in ("fleet_single_lap_s", "fleet_repeat_lap_s", "omx_cycle_s"):
        b, c = base_metrics[metric], cand_metrics[metric]
        if b > 0 and (c - b) / b * 100.0 > max_regression_pct:
            regressions.append(f"{metric} regressed by {(c - b) / b * 100.0:.2f}% (> {max_regression_pct}%)")
    verdict = "PASS" if not regressions else "REJECT"
    deltas = {k: {"baseline": base_metrics[k], "candidate": cand_metrics[k], "delta": round(cand_metrics[k] - base_metrics[k], 4)}
              for k in base_metrics}
    return {
        "verdict": verdict,
        "baseline_digest": validated["baseline_digest"],
        "candidate_digest": validated["candidate_digest"],
        "required_verify_tiers": validated["required_verify_tiers"],
        "diff": validated["diff"],
        "warnings": validated["warnings"],
        "regressions": regressions,
        "metrics": deltas,
    }


def _export_core_api(validated: dict[str, Any], out_path: Path) -> dict[str, Any]:
    mapping = {
        "core.safety.manual_linear": "manual_linear",
        "core.safety.manual_angular": "manual_angular",
        "core.safety.fleet_linear": "fleet_linear",
        "core.safety.fleet_angular": "fleet_angular",
    }
    payload = {mapping[k]: float(v["new"]) for k, v in validated["diff"].items() if k in mapping}
    if not payload:
        raise ValueError("candidate contains no core D-1005 runtime speed fields")
    _atomic_write_text(out_path, json.dumps(payload, indent=2) + "\n")
    return {"target": "core-api", "path": str(out_path), "payload": payload}


def _export_omx_params(repo_root: Path, validated: dict[str, Any], out_path: Path, base_path: Path | None) -> dict[str, Any]:
    with _sys_paths(repo_root / "deploy/robot/omx"):
        import cell_params as prm

    previous_file = json.loads(base_path.read_text(encoding="utf-8-sig")) if base_path and base_path.exists() else (
        json.loads(out_path.read_text(encoding="utf-8-sig")) if out_path.exists() else {"schema": prm.SCHEMA, "params": {}}
    )
    params = dict(previous_file.get("params") or {})
    history_changes = []
    for key, info in validated["diff"].items():
        if not key.startswith("omx.cell_params."):
            continue
        prm_name = key.removeprefix("omx.cell_params.")
        dflt, unit, _, _ = prm.DEFAULTS[prm_name]
        before = params.get(prm_name)
        val = int(info["new"]) if isinstance(dflt, int) and not isinstance(dflt, bool) else float(info["new"])
        params[prm_name] = {"value": val, "unit": unit, "source": info["source"], "evidence": info["evidence"]}
        history_changes.append({"name": prm_name, "from": info["old"], "to": val, "before": before})
    if not history_changes:
        raise ValueError("candidate contains no omx.cell_params.* overrides")
    doc = {"schema": prm.SCHEMA, "params": params}
    eff = prm.validate(doc)
    _atomic_write_text(out_path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    hist = Path(f"{out_path}.history.jsonl")
    with hist.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"digest": prm.digest(eff), "changes": history_changes}) + "\n")
    return {"target": "omx-params", "path": str(out_path), "history": str(hist), "sha": prm.digest(eff)}


def _format_gate_md(report: dict[str, Any]) -> str:
    lines = [
        f"# Speed Tuning Gate Report — VERDICT: {report['verdict']}",
        "",
        f"- Baseline digest: `{report['baseline_digest']}`",
        f"- Candidate digest: `{report['candidate_digest']}`",
        f"- Required verification tiers: `{', '.join(report['required_verify_tiers']) or 'none'}`",
        "",
        "## Metrics",
        "| Metric | Baseline | Candidate | Delta |",
        "|---|---:|---:|---:|",
    ]
    for name, row in report["metrics"].items():
        lines.append(f"| `{name}` | {row['baseline']} | {row['candidate']} | {row['delta']:+.4f} |")
    if report["regressions"]:
        lines.extend(["", "## Regressions", *[f"- {r}" for r in report["regressions"]]])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("audit", "bench", "gate", "export"):
        p = sub.add_parser(name)
        p.add_argument("--repo", type=Path, default=REPO_ROOT_DEFAULT)
        if name in ("bench", "gate", "export"):
            p.add_argument("--candidate", type=Path, required=(name in ("gate", "export")))
        if name == "audit":
            p.add_argument("--json", action="store_true")
        if name in ("audit", "bench", "export"):
            p.add_argument("--out", type=Path, required=(name == "export"))
        if name == "gate":
            p.add_argument("--out-dir", type=Path)
            p.add_argument("--max-regression-pct", type=float, default=5.0)
        if name == "export":
            p.add_argument("--target", choices=("core-api", "omx-params"), required=True)
            p.add_argument("--base", type=Path)
            p.add_argument("--backup", type=Path)
    rb = sub.add_parser("rollback")
    rb.add_argument("--backup", type=Path, required=True)
    rb.add_argument("--target", type=Path, required=True)

    args = ap.parse_args(argv)
    if args.cmd == "rollback":
        if not args.backup.exists():
            raise FileNotFoundError(f"backup file not found: {args.backup}")
        args.target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(args.backup, args.target)
        print(json.dumps({"rolled_back": str(args.target), "from": str(args.backup)}))
        return 0

    reg = _load_registry(args.repo)
    if args.cmd == "audit":
        res = reg.audit_repo(args.repo)
        txt = json.dumps(res, indent=2) + "\n"
        if args.out:
            _atomic_write_text(args.out, txt)
        if args.json:
            print(txt, end="")
        else:
            print(f"audit ok={res['ok']} count={res['count']} digest={res['digest']} warnings={len(res['warnings'])}")
            for w in res["warnings"]:
                print("WARN:", w)
            for v in res["violations"]:
                print("FAIL:", v)
        return 0 if res["ok"] else 1

    if args.cmd == "bench":
        audit = reg.audit_repo(args.repo)
        if not audit["ok"]:
            print(json.dumps(audit, indent=2))
            return 1
        out = {"baseline": run_bench(args.repo, audit["values"])}
        if args.candidate:
            cand = reg.validate_candidate(args.repo, json.loads(args.candidate.read_text(encoding="utf-8-sig")))
            out["candidate"] = run_bench(args.repo, cand["values"])
        txt = json.dumps(out, indent=2) + "\n"
        if args.out:
            _atomic_write_text(args.out, txt)
        print(txt, end="")
        return 0

    cand_raw = json.loads(args.candidate.read_text(encoding="utf-8-sig"))
    if args.cmd == "gate":
        report = run_gate(args.repo, cand_raw, args.max_regression_pct)
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(args.out_dir / "report.json", json.dumps(report, indent=2) + "\n")
            _atomic_write_text(args.out_dir / "report.md", _format_gate_md(report))
        print(json.dumps({"verdict": report["verdict"], "metrics": report["metrics"], "regressions": report["regressions"]}, indent=2))
        return 0 if report["verdict"] == "PASS" else 1

    validated = reg.validate_candidate(args.repo, cand_raw)
    if args.backup and args.out.exists():
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(args.out, args.backup)
    res = _export_core_api(validated, args.out) if args.target == "core-api" else _export_omx_params(args.repo, validated, args.out, args.base)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
