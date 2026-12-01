"""Cross-stack speed and motion parameter registry, provenance validation, and consistency checks."""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import yaml

SCHEMA_CANDIDATE = "rosy.speed-tuning-candidate/1"
ALLOWED_SOURCES = ("measured", "sim", "theory", "tuned")


@dataclass(frozen=True)
class ParamSpec:
    """Single source of truth metadata for one speed or motion timing parameter."""

    key: str
    subsystem: str
    source_path: str
    source_kind: str  # "yaml_core" | "yaml_nav2" | "py_const" | "cell_default"
    lookup: str       # dotted YAML key, Python constant name, or cell_params key
    unit: str
    hard_min: float
    hard_max: float
    safety_class: str  # "invariant" | "ceiling" | "tunable"
    reload_mode: str   # "live_api" | "site_rules" | "cell_params" | "restart"
    verify_tier: str   # "host_unit" | "sim_gazebo" | "real_bench"
    description: str


def _spec(key, sub, path, kind, lookup, unit, lo, hi, sclass, rmode, vtier, desc):
    return ParamSpec(key, sub, path, kind, lookup, unit, float(lo), float(hi), sclass, rmode, vtier, desc)


_CORE_CFG = "contracts/foundation/config/rosy_default.yaml"
_NAV2_CFG = "middleware/drive/planning/nav2/params/nav2_params.yaml"
_SPEED_TBL = "operations/fleet/fleet/speed_table.py"
_ROAD_SPD = "operations/fleet/fleet/server/trips/trip_road_speed.py"
_LANE_PRG = "operations/fleet/fleet/lane_progress.py"
_SITE_RLS = "operations/fleet/fleet/site_rules.py"
_CHUNK_LIB = "middleware/devices/omx/adapter/omx_adapter/chunk_library.py"
_MOTION_PR = "middleware/devices/omx/adapter/omx_adapter/motion_profile.py"
_GUARD_DEV = "deploy/robot/omx/guarded_device.py"
_CELL_PRM = "deploy/robot/omx/cell_params.py"

CATALOG: tuple[ParamSpec, ...] = (
    # CORE (rosy_default.yaml)
    _spec("core.safety.manual_linear", "core", _CORE_CFG, "yaml_core", "safety.manual_linear", "m/s", 0.01, 0.25, "tunable", "live_api", "host_unit", "Manual teleop linear speed limit"),
    _spec("core.safety.manual_angular", "core", _CORE_CFG, "yaml_core", "safety.manual_angular", "rad/s", 0.05, 1.20, "tunable", "live_api", "host_unit", "Manual teleop angular speed limit"),
    _spec("core.safety.fleet_linear", "core", _CORE_CFG, "yaml_core", "safety.fleet_linear", "m/s", 0.01, 0.25, "tunable", "live_api", "sim_gazebo", "Autonomous fleet linear speed limit"),
    _spec("core.safety.fleet_angular", "core", _CORE_CFG, "yaml_core", "safety.fleet_angular", "rad/s", 0.05, 1.20, "tunable", "live_api", "sim_gazebo", "Autonomous fleet angular speed limit"),
    _spec("core.safety.charge_return_linear", "core", _CORE_CFG, "yaml_core", "safety.charge_return_linear", "m/s", 0.01, 0.20, "tunable", "restart", "real_bench", "Battery-critical return linear ceiling"),
    _spec("core.navigation.max_linear_velocity", "core", _CORE_CFG, "yaml_core", "navigation.max_linear_velocity", "m/s", 0.05, 0.30, "ceiling", "restart", "real_bench", "Hardware profile linear velocity ceiling"),
    _spec("core.navigation.max_angular_velocity", "core", _CORE_CFG, "yaml_core", "navigation.max_angular_velocity", "rad/s", 0.10, 1.50, "ceiling", "restart", "real_bench", "Hardware profile angular velocity ceiling"),
    _spec("core.line_follow.cruise_speed", "core", _CORE_CFG, "yaml_core", "line_follow.cruise_speed", "m/s", 0.01, 0.10, "tunable", "restart", "sim_gazebo", "Line-follow nominal cruise linear speed"),
    _spec("core.line_follow.max_linear", "core", _CORE_CFG, "yaml_core", "line_follow.max_linear", "m/s", 0.01, 0.10, "ceiling", "restart", "real_bench", "Line-follow hard linear ceiling"),
    _spec("core.line_follow.max_angular", "core", _CORE_CFG, "yaml_core", "line_follow.max_angular", "rad/s", 0.05, 1.00, "ceiling", "restart", "real_bench", "Line-follow hard angular ceiling"),
    _spec("core.line_follow.obstacle_decel_mps2", "core", _CORE_CFG, "yaml_core", "line_follow.obstacle_decel_mps2", "m/s^2", 0.10, 2.50, "ceiling", "restart", "real_bench", "Conservative mobile-base braking decel"),
    _spec("core.line_follow.crosswalk_clear_s", "core", _CORE_CFG, "yaml_core", "line_follow.crosswalk_clear_s", "s", 0.50, 15.0, "tunable", "restart", "real_bench", "Crosswalk continuous clear scan wait"),
    _spec("core.line_follow.crosswalk_cross_speed", "core", _CORE_CFG, "yaml_core", "line_follow.crosswalk_cross_speed", "m/s", 0.01, 0.10, "tunable", "restart", "real_bench", "Speed while crossing camera crosswalk"),
    # Nav2 (nav2_params.yaml)
    _spec("nav2.FollowPath.desired_linear_vel", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.desired_linear_vel", "m/s", 0.02, 0.30, "tunable", "restart", "sim_gazebo", "RPP nominal cruise speed"),
    _spec("nav2.FollowPath.rotate_to_heading_angular_vel", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.rotate_to_heading_angular_vel", "rad/s", 0.10, 1.00, "tunable", "restart", "sim_gazebo", "RPP in-place rotation velocity"),
    _spec("nav2.FollowPath.regulated_linear_scaling_min_radius", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.regulated_linear_scaling_min_radius", "m", 0.05, 0.80, "tunable", "restart", "sim_gazebo", "RPP curve slowdown activation radius"),
    _spec("nav2.FollowPath.regulated_linear_scaling_min_speed", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.regulated_linear_scaling_min_speed", "m/s", 0.01, 0.15, "tunable", "restart", "sim_gazebo", "RPP minimum regulated curve speed"),
    _spec("nav2.FollowPath.min_lookahead_dist", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.min_lookahead_dist", "m", 0.05, 0.40, "tunable", "restart", "sim_gazebo", "RPP minimum lookahead distance"),
    _spec("nav2.FollowPath.max_lookahead_dist", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.max_lookahead_dist", "m", 0.08, 0.60, "tunable", "restart", "sim_gazebo", "RPP maximum lookahead distance"),
    _spec("nav2.FollowPath.lookahead_time", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.FollowPath.lookahead_time", "s", 0.30, 4.00, "tunable", "restart", "sim_gazebo", "RPP velocity-scaled lookahead time"),
    _spec("nav2.general_goal_checker.xy_goal_tolerance", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.general_goal_checker.xy_goal_tolerance", "m", 0.01, 0.15, "tunable", "restart", "sim_gazebo", "Goal checker XY arrival radius"),
    _spec("nav2.general_goal_checker.yaw_goal_tolerance", "nav2", _NAV2_CFG, "yaml_nav2", "controller_server.ros__parameters.general_goal_checker.yaw_goal_tolerance", "rad", 0.02, 0.40, "tunable", "restart", "sim_gazebo", "Goal checker yaw arrival tolerance"),
    # Fleet
    _spec("fleet.speed_table.DECEL_MPS2", "fleet", _SPEED_TBL, "py_const", "DECEL_MPS2", "m/s^2", 0.10, 2.50, "tunable", "restart", "host_unit", "Fleet road profile braking deceleration"),
    _spec("fleet.speed_table.ACCEL_MPS2", "fleet", _SPEED_TBL, "py_const", "ACCEL_MPS2", "m/s^2", 0.10, 2.50, "tunable", "restart", "host_unit", "Fleet road profile startup acceleration"),
    _spec("fleet.speed_table.STRIPE_MPS", "fleet", _SPEED_TBL, "py_const", "STRIPE_MPS", "m/s", 0.02, 0.15, "tunable", "restart", "sim_gazebo", "Speed cap across slow/stop stripe"),
    _spec("fleet.speed_table.STRIPE_HALF_M", "fleet", _SPEED_TBL, "py_const", "STRIPE_HALF_M", "m", 0.02, 0.20, "tunable", "restart", "sim_gazebo", "Half-width of slow/stop stripe cap"),
    _spec("fleet.trip_road_speed.GRANT_S", "fleet", _ROAD_SPD, "py_const", "GRANT_S", "s", 0.30, 3.00, "tunable", "restart", "sim_gazebo", "Road speed lease horizon and lookahead"),
    _spec("fleet.lane_progress.MIN_GAP_M", "fleet", _LANE_PRG, "py_const", "MIN_GAP_M", "m", 0.20, 1.00, "invariant", "restart", "real_bench", "Hard minimum centre-to-centre gap"),
    _spec("fleet.lane_progress.TARGET_GAP_M", "fleet", _LANE_PRG, "py_const", "TARGET_GAP_M", "m", 0.20, 1.50, "tunable", "restart", "sim_gazebo", "Nominal platoon following gap"),
    _spec("fleet.site_rules.FOLLOW_SPEED_MPS", "fleet", _SITE_RLS, "py_const", "FOLLOW_SPEED_MPS", "m/s", 0.02, 0.20, "ceiling", "site_rules", "sim_gazebo", "Default Fleet follow speed ceiling"),
    # OMX
    _spec("omx.chunk_library.GUARD_UNITS_PER_S", "omx", _CHUNK_LIB, "py_const", "GUARD_UNITS_PER_S", "unit/s", 1.0, 5.0, "invariant", "restart", "real_bench", "Hard chunk library normalized velocity cap"),
    _spec("omx.motion_profile.GUARD_ACCEL_UNITS_S2", "omx", _MOTION_PR, "py_const", "GUARD_ACCEL_UNITS_S2", "unit/s^2", 1.0, 5.0, "invariant", "restart", "real_bench", "Hard motion profile normalized accel cap"),
    _spec("omx.guarded_device.TRACK_DEG_S", "omx", _GUARD_DEV, "py_const", "TRACK_DEG_S", "deg/s", 1.0, 10.0, "invariant", "restart", "real_bench", "Hard body/teacher follower speed cap"),
    _spec("omx.guarded_device.LEAD_DEG", "omx", _GUARD_DEV, "py_const", "LEAD_DEG", "deg", 1.0, 5.0, "invariant", "restart", "real_bench", "Hard follower tracking lead bound"),
    _spec("omx.cell_params.runner.pace_lag", "omx", _CELL_PRM, "cell_default", "runner.pace_lag", "joint_unit", 0.1, 5.0, "tunable", "cell_params", "real_bench", "Adaptive chunk pacing lag threshold"),
    _spec("omx.cell_params.runner.pace_max_s", "omx", _CELL_PRM, "cell_default", "runner.pace_max_s", "s", 0.1, 30.0, "tunable", "cell_params", "host_unit", "Maximum pause wait on lag before hold"),
    _spec("omx.cell_params.runner.speed_min", "omx", _CELL_PRM, "cell_default", "runner.speed_min", "ratio", 0.2, 1.0, "tunable", "cell_params", "real_bench", "Minimum adaptive speed scale factor"),
    _spec("omx.cell_params.runner.speed_adapt", "omx", _CELL_PRM, "cell_default", "runner.speed_adapt", "flag", 0.0, 1.0, "tunable", "cell_params", "real_bench", "Enable adaptive speed scaling"),
    _spec("omx.cell_params.policy.hold_frames", "omx", _CELL_PRM, "cell_default", "policy.hold_frames", "count", 1.0, 30.0, "tunable", "cell_params", "sim_gazebo", "Frames held to confirm object settle"),
    _spec("omx.cell_params.auto.fold_before_transport", "omx", _CELL_PRM, "cell_default", "auto.fold_before_transport", "flag", 0.0, 1.0, "tunable", "cell_params", "real_bench", "Fold arm between pick lift and place"),
)

BY_KEY: dict[str, ParamSpec] = {spec.key: spec for spec in CATALOG}


def _nested_get(data: dict, dotted: str) -> Any:
    cur: Any = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(f"missing YAML key {dotted!r}")
        cur = cur[part]
    return cur


def _extract_py_consts(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t, v = node.targets[0], node.value
            try:
                val = ast.literal_eval(v)
            except Exception:
                continue
            if isinstance(t, ast.Name) and isinstance(val, (int, float)) and not isinstance(val, bool):
                found[t.id] = val
            elif isinstance(t, ast.Tuple) and isinstance(val, tuple) and len(t.elts) == len(val):
                for elt, item in zip(t.elts, val):
                    if isinstance(elt, ast.Name) and isinstance(item, (int, float)) and not isinstance(item, bool):
                        found[elt.id] = item
    return found


def _extract_cell_defaults(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in node.targets):
            raw = ast.literal_eval(node.value)
            return {k: v[0] for k, v in raw.items()}
    raise KeyError(f"DEFAULTS missing in {path}")


def read_repo_values(repo_root: Path) -> dict[str, float | int]:
    """Read current shipped parameter values directly from YAML and Python sources without ROS deps."""
    root = Path(repo_root)
    yaml_cache: dict[str, dict] = {}
    py_cache: dict[str, dict] = {}
    cell_cache: dict[str, dict] = {}
    values: dict[str, float | int] = {}
    for spec in CATALOG:
        p = root / spec.source_path
        if spec.source_kind in ("yaml_core", "yaml_nav2"):
            data = yaml_cache.setdefault(spec.source_path, yaml.safe_load(p.read_text(encoding="utf-8")) or {})
            values[spec.key] = _nested_get(data, spec.lookup)
        elif spec.source_kind == "py_const":
            consts = py_cache.setdefault(spec.source_path, _extract_py_consts(p))
            values[spec.key] = consts[spec.lookup]
        elif spec.source_kind == "cell_default":
            defaults = cell_cache.setdefault(spec.source_path, _extract_cell_defaults(p))
            values[spec.key] = defaults[spec.lookup]
        else:
            raise ValueError(f"unsupported source_kind {spec.source_kind!r}")
    return values


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def check_invariants(values: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return `(violations, warnings)` for bounds and cross-layer physical consistency."""
    violations: list[str] = []
    warnings: list[str] = []
    for spec in CATALOG:
        if spec.key not in values:
            violations.append(f"{spec.key}: missing value")
            continue
        v = values[spec.key]
        if not _is_num(v):
            violations.append(f"{spec.key}: non-finite or non-numeric value {v!r}")
            continue
        if not spec.hard_min <= float(v) <= spec.hard_max:
            violations.append(f"{spec.key}: {v} outside [{spec.hard_min}, {spec.hard_max}] {spec.unit}")
    if violations:
        return violations, warnings
    checks = [
        ("nav2.FollowPath.desired_linear_vel", "<=", "core.navigation.max_linear_velocity"),
        ("core.line_follow.cruise_speed", "<=", "core.line_follow.max_linear"),
        ("core.line_follow.max_linear", "<=", "core.safety.manual_linear"),
        ("core.safety.manual_linear", "<=", "core.navigation.max_linear_velocity"),
        ("core.safety.fleet_linear", "<=", "core.navigation.max_linear_velocity"),
        ("core.safety.fleet_angular", "<=", "core.navigation.max_angular_velocity"),
        ("nav2.FollowPath.min_lookahead_dist", ">", "nav2.general_goal_checker.xy_goal_tolerance"),
        ("nav2.FollowPath.min_lookahead_dist", "<=", "nav2.FollowPath.max_lookahead_dist"),
        ("fleet.lane_progress.MIN_GAP_M", "<=", "fleet.lane_progress.TARGET_GAP_M"),
    ]
    for a, op, b in checks:
        va, vb = float(values[a]), float(values[b])
        if (op == "<=" and not va <= vb) or (op == ">" and not va > vb):
            violations.append(f"cross-layer invariant failed: {a} ({va}) must satisfy {op} {b} ({vb})")
    if float(values["fleet.speed_table.DECEL_MPS2"]) < float(values["core.line_follow.obstacle_decel_mps2"]):
        warnings.append("fleet.speed_table.DECEL_MPS2 is below core.line_follow.obstacle_decel_mps2 (conservative curve braking)")
    if float(values["core.safety.charge_return_linear"]) < float(values["core.safety.fleet_linear"]):
        warnings.append("core.safety.charge_return_linear caps battery-return speed below fleet_linear")
    return violations, warnings


def catalog_digest(values: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def audit_repo(repo_root: Path) -> dict[str, Any]:
    """Audit live repo speed/motion defaults and cross-layer invariants."""
    values = read_repo_values(repo_root)
    violations, warnings = check_invariants(values)
    return {
        "ok": not violations,
        "count": len(values),
        "digest": catalog_digest(values),
        "violations": violations,
        "warnings": warnings,
        "values": values,
    }


def validate_candidate(repo_root: Path, candidate: dict[str, Any]) -> dict[str, Any]:
    """Validate a candidate tuning file with strict provenance and invariant protection."""
    if not isinstance(candidate, dict) or candidate.get("schema") != SCHEMA_CANDIDATE:
        raise ValueError(f"candidate schema must be {SCHEMA_CANDIDATE!r}")
    overrides = candidate.get("overrides")
    if not isinstance(overrides, dict) or not overrides:
        raise ValueError("candidate must provide a non-empty 'overrides' mapping")
    baseline = read_repo_values(repo_root)
    merged = dict(baseline)
    diff: dict[str, dict[str, Any]] = {}
    tiers: set[str] = set()
    for key, entry in overrides.items():
        spec = BY_KEY.get(key)
        if spec is None:
            raise ValueError(f"unknown registry parameter {key!r}")
        if spec.safety_class == "invariant":
            raise ValueError(f"{key}: invariant parameter cannot be tuned by candidate overrides")
        if not isinstance(entry, dict) or not {"value", "source", "evidence"} <= entry.keys():
            raise ValueError(f"{key}: override requires value, source, and evidence")
        val = entry["value"]
        if not _is_num(val):
            raise ValueError(f"{key}: override value must be finite numeric, got {val!r}")
        if entry["source"] not in ALLOWED_SOURCES:
            raise ValueError(f"{key}: source {entry['source']!r} not in {ALLOWED_SOURCES}")
        if not isinstance(entry["evidence"], str) or not entry["evidence"].strip():
            raise ValueError(f"{key}: non-empty provenance evidence string is required")
        if not spec.hard_min <= float(val) <= spec.hard_max:
            raise ValueError(f"{key}: {val} outside [{spec.hard_min}, {spec.hard_max}] {spec.unit}")
        merged[key] = val
        diff[key] = {"old": baseline[key], "new": val, "source": entry["source"], "evidence": entry["evidence"]}
        tiers.add(spec.verify_tier)
    violations, warnings = check_invariants(merged)
    if violations:
        raise ValueError("; ".join(violations))
    return {
        "schema": SCHEMA_CANDIDATE,
        "baseline_digest": catalog_digest(baseline),
        "candidate_digest": catalog_digest(merged),
        "required_verify_tiers": sorted(tiers),
        "diff": diff,
        "warnings": warnings,
        "values": merged,
        "specs": {k: asdict(BY_KEY[k]) for k in diff},
    }
