"""Fail-closed Rosy World Real-to-Sim spec, verification and export pipeline (D-1094).

CLI: spec | verify | export; exits 1 on refusal.
Artifacts are LOCAL evidence (D-91); nothing here accepts a real robot.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any
import yaml

HERE = Path(__file__).resolve().parent
for _rel in (".", "../../operations/fleet", "../../contracts/foundation"):
    _p = str((HERE / _rel).resolve())
    if _p not in sys.path:
        sys.path.insert(0, _p)
import build_isaac_site_scene  # noqa: E402
import omx_physics  # noqa: E402
import world_env_adapter as env_adapter  # noqa: E402
import world_r2s_calibrate as r2s  # noqa: E402
import world_s3_baseline as s3  # noqa: E402

WORLD_SPEC_SCHEMA = "rosy.world.spec.v1"
WORLD_VERIFY_SCHEMA = "rosy.world.verification.v1"
EXPORT_BUNDLE_SCHEMA = "rosy.world.export-bundle.v1"
G1_REQUIRED_PLACES = ("C2", "S1", "S3")
G1_STAGES = ("c2_departure", "s1_yield", "s3_stop", "cell_claim", "arm_s_to_belt", "belt_transit", "ab_stack")
DEFAULT_PHYSICS_CANDIDATE = "servo-antijitter-20261112"
ARMS = ("arm_s", "arm_a", "arm_b")
JOINTS = ("joint1", "joint2", "joint3", "joint4", "joint5", "gripper_joint_1")
JOINT_KEYS = ("kp", "kv", "damping", "armature", "frictionloss", "force")
PHYSICAL_ASSETS = {"site_registration": "equipment/site-registration.json", "cell_equipment": "equipment/cell-equipment.json.gz", "site_equipment": "equipment/site-equipment.json.gz"}
MAP_WORLD_REL = "middleware/perception/map/map_world_261026/worlds/map_world_261026.world"


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {token}")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(obj: dict, *, skip: tuple[str, ...]) -> str:
    clean = {k: v for k, v in obj.items() if k not in skip}
    return _sha(json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode())


def canonical_physics_sha256(physics: dict) -> str:
    """SHA-256 of the physics contract, excluding its own digest."""
    return _canonical(physics, skip=("physics_sha256",))


def canonical_spec_sha256(spec: dict) -> str:
    """SHA-256 of the world spec, excluding digest and generation timestamp."""
    return _canonical(spec, skip=("world_spec_sha256", "generated_utc"))


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    if not isinstance(data, dict): raise ValueError(f"{path}: expected JSON object")
    return data


def _read_sums(handoff: Path) -> dict[str, str]:
    """Read SHA256SUMS.txt; digest is field one, path is the rest of a line."""
    path = handoff / "SHA256SUMS.txt"
    if not path.is_file(): raise ValueError(f"{path}: missing SHA256SUMS.txt")
    sums = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, sep, rel = line.strip().partition("  ")
        if sep and digest and rel: sums[rel] = digest.lower()
    return sums


def _verify_sums(handoff: Path, sums: dict[str, str]) -> None:
    """Fail closed: every listed file must exist and match its recorded digest."""
    for rel, expected in sums.items():
        path = handoff / rel
        if not path.is_file() or _sha(path.read_bytes()) != expected:
            raise ValueError(f"{rel}: missing or SHA-256 mismatch")


def _asset_paths(root: Path | None, sums: dict[str, str] | None = None) -> dict[str, Path | None]:
    if root is None:
        return {key: None for key in (*PHYSICAL_ASSETS, "geometry")}

    def _pick(candidates: tuple[str, ...]) -> Path | None:
        for rel in candidates:
            if (root / rel).is_file() and (sums is None or rel in sums):
                return root / rel
        return None

    found = {key: _pick((rel, rel.replace("equipment/", "data/"))) for key, rel in PHYSICAL_ASSETS.items()}
    found["geometry"] = _pick(("isaac/geometry-check.json", "data/geometry-check.json"))
    return found


def _site_map_path(root: Path | None, sums: dict[str, str], explicit: str | Path | None = None) -> Path | None:
    if explicit is not None:
        return Path(explicit) if Path(explicit).is_file() else None
    if root is None:
        return None
    for rel in ("site-map/world_261026_v7_active.json", "data/site-map.json", "site-map.json"):
        if (root / rel).is_file() and (not sums or rel in sums):
            return root / rel
    return None


def _recorded_hash(sums: dict[str, str], path: Path | None, root: Path | None, *, require_in_sums: bool = False) -> str | None:
    if path is None:
        return None
    rel = path.relative_to(root).as_posix() if root is not None and path.is_relative_to(root) else path.name
    if require_in_sums:
        return sums.get(rel)
    return sums.get(rel) or _sha(path.read_bytes())


def _physics_contract(root: Path, candidate: str) -> dict:
    """Resolve one omx_physics candidate into SI leaves (1-SSOT, no copied constants)."""
    doc = omx_physics.load(root / "learning/envs/isaac/cell_physics.yaml")
    ph = omx_physics.Physics(candidate, doc)
    arms = {arm: {joint: {k: v for k, v in ph.joint(arm, joint).items() if k in JOINT_KEYS} for joint in JOINTS} for arm in ARMS}
    container = dict(ph.container())
    container["mass_kg"] = container.pop("mass", None)
    container["mujoco_priority_required"] = bool(container["friction"][0] < 1.0)  # cell_physics.yaml:7
    contract = {
        "timestep_s": 0.002, "gravity_m_s2": [0.0, 0.0, -9.81],
        "omx": {"candidate": candidate, "chain": list(ph.chain), "arms": arms,
                "gravity_hold": ph.gravity_hold(), "container": container,
                "physics_source": str(doc["candidates"][candidate].get("source", ""))},
        "pinky": {}, "surfaces": {"bay_rail_friction": 0.3, "perimeter_wall_friction": 0.9,
                                  "source": "map_world_261026.world"},
        "mujoco_priority_rule": "cell_physics.yaml:7 - friction[0] < 1.0 requires geom priority=1",
        "isaac_drive_unit_contract": {"linear": "m/s", "angular": "rad/s", "metersPerUnit": 1.0,
                                       "source": "build_isaac_site_scene.build"},
    }
    contract["physics_sha256"] = canonical_physics_sha256(contract)
    return contract


def create_world_spec(*, world_id: str, handoff_dir: str | Path | None = None,
                      bundle_dir: str | Path | None = None, site_map_path: str | Path | None = None,
                      physics_candidate: str = DEFAULT_PHYSICS_CANDIDATE, repo_root: str | Path | None = None) -> dict:
    """Build a deterministic spec; absent physical assets are recorded, never hidden."""
    wid = env_adapter.validate_world_id(world_id)
    root = Path(repo_root).resolve() if repo_root else HERE.parents[1]
    handoff, bundle = (Path(p).resolve() if p else None for p in (handoff_dir, bundle_dir))
    source, sums = handoff or bundle, (_read_sums(handoff) if handoff else {})
    if handoff:
        _verify_sums(handoff, sums)
    assets = _asset_paths(source, sums if handoff else None)
    missing = [rel for key, rel in PHYSICAL_ASSETS.items() if assets.get(key) is None]
    reg_path, cell_path, geom_path = assets["site_registration"], assets["cell_equipment"], assets["geometry"]
    reg = _read_json(reg_path) if reg_path else {}
    cell_doc = None
    if cell_path:
        with gzip.open(cell_path, "rt", encoding="utf-8") as handle: cell_doc = json.load(handle)
    geom = _read_json(geom_path) if geom_path else {}
    site = _site_map_path(source, sums if handoff else {}, site_map_path)
    site_doc = _read_json(site) if site else {}
    inner = site_doc.get("map") if isinstance(site_doc.get("map"), dict) else site_doc
    in_sums = bool(handoff)
    site_hash = _recorded_hash(sums, site, source, require_in_sums=in_sums and site_map_path is None)
    reg_hash = _recorded_hash(sums, reg_path, source, require_in_sums=in_sums)
    geometry_yaml = root / "middleware/devices/pinky/profile/config/geometry.yaml"
    nominal = yaml.safe_load(geometry_yaml.read_text(encoding="utf-8"))
    tray = env_adapter.load_pinky_tray_fingerprint(geometry_yaml)
    physics = _physics_contract(root, physics_candidate)
    physics["pinky"] = {"wheels": {k: nominal["wheels"][k] for k in ("radius_m", "separation_m", "joint_y_m")},
                        "caster": dict(nominal["caster"]), "footprint": dict(nominal["footprint"]),
                        "cargo_tray": tray, "mass_kg": 1.45, "inertia_kg_m2": [0.008, 0.009, 0.012],
                        "source": "urdf_nominal"}
    physics["physics_sha256"] = canonical_physics_sha256(physics)  # Pinky filled after the first digest.
    site_from_cell = reg.get("site_from_cell") or {}
    arm_site = r2s.transform_arm_bases_to_site(site_from_cell, geom.get("arm_axes_m"))
    spec: dict[str, Any] = {
        "schema": WORLD_SPEC_SCHEMA, "world_id": wid, "generated_utc": datetime.now(timezone.utc).isoformat(),
        "sources": {"handoff": handoff.as_posix() if handoff else None, "bundle": bundle.as_posix() if bundle else None},
        "physics": physics,
        "site_map": {"schema": inner.get("schema", "rosy.site_map/1"), "map_id": inner.get("map_id"),
                     "version": site_doc.get("version"), "sha256": site_hash,
                     "source": site.as_posix() if site else None, "places": inner.get("places", []),
                     "edges": inner.get("edges", []), "turn_bans": inner.get("turn_bans", [])},
        "registration": {"schema": reg.get("schema"), "sha256": reg_hash,
                         "source": reg_path.as_posix() if reg_path else None,
                         "site_from_cell": site_from_cell, "bundle": reg.get("bundle", {})},
        "cell": {"cell_equipment_sha256": _recorded_hash(sums, cell_path, source, require_in_sums=in_sums),
                 "site_equipment_sha256": _recorded_hash(sums, assets["site_equipment"], source, require_in_sums=in_sums),
                 "equipment_schema": cell_doc.get("schema") if cell_doc else None,
                 "arm_bases_site": arm_site["arm_bases_site"], "arm_span_mm": arm_site["span_mm"],
                 "preset": str(geom.get("preset", "v24-20261114-cad194")),
                 "s3_limits": s3.validate_limits(s3.S3_ZONE_PRECISION_STOP)},
        "geometry": {"schema": geom.get("schema"), "sha256": _recorded_hash(sums, geom_path, source, require_in_sums=in_sums),
                     "source": geom_path.as_posix() if geom_path else None, "preset": geom.get("preset"),
                     "plate_inner_gap_mm": geom.get("plate_inner_gap_mm")},
        "cameras": r2s.transform_d435_to_site(site_from_cell) if site_from_cell else None,
        "parity": env_adapter.build_parity_fingerprint(site_map_sha256=site_hash or "",
                  registration_sha256=reg_hash, has_cargo_tray=True, cargo_tray=tray),
        "missing_physical_assets": missing,
    }
    spec["world_spec_sha256"] = canonical_spec_sha256(spec)
    return spec


def _non_finite_paths(obj: Any, path: str = "$") -> list[str]:
    if isinstance(obj, dict): return [p for k, v in obj.items() for p in _non_finite_paths(v, f"{path}.{k}")]
    if isinstance(obj, (list, tuple)): return [p for i, v in enumerate(obj) for p in _non_finite_paths(v, f"{path}[{i}]")]
    return [path] if isinstance(obj, float) and not math.isfinite(obj) else []


def _reachable(places: dict, edges: list, start: str, goal: str) -> bool:
    adjacent: dict[str, list[str]] = {}
    for e in edges:
        if isinstance(e, dict) and e.get("from") and e.get("to"):
            adjacent.setdefault(e["from"], []).append(e["to"])
            if e.get("direction") == "two_way": adjacent.setdefault(e["to"], []).append(e["from"])
    seen, queue = {start}, [start]
    while queue:
        node = queue.pop(0)
        if node == goal: return True
        queue.extend(n for n in adjacent.get(node, []) if not seen.add(n))
    return False


def verify_world_spec(spec: dict, *, require_g1_places: bool = True,
                      require_physical_assets: bool = True) -> dict:
    """Six fail-closed checks; an unconfirmed map gate warns but does not refuse."""
    checks, reasons, warnings = {}, [], []

    def record(name: str, why: list[str]) -> None:
        checks[name] = {"ok": not why, "reasons": list(why)}
        reasons.extend(f"{name}:{item}" for item in why)

    why = []  # 1. schema, self-hashes, finite numeric leaves.
    if spec.get("schema") != WORLD_SPEC_SCHEMA: why.append("schema_mismatch")
    physics = spec.get("physics", {})
    for value, got, digest, label in ((spec, spec.get("world_spec_sha256"), canonical_spec_sha256, "world_spec"),
                                      (physics, physics.get("physics_sha256"), canonical_physics_sha256, "physics")):
        try:
            if digest(value) != got: why.append(f"{label}_sha256_mismatch")
        except (TypeError, ValueError, KeyError): why.append(f"{label}_not_canonical_json")
    why.extend(f"non_finite:{p}" for p in _non_finite_paths(spec))
    record("schema_and_hash", why)

    why = []  # 2. SI physics sanity.
    omx, pinky, cont = physics.get("omx", {}), physics.get("pinky", {}), physics.get("omx", {}).get("container", {})
    if not 0 < float(physics.get("timestep_s", 0)) <= 0.02: why.append("timestep_out_of_range")
    if float(physics.get("gravity_m_s2", [0, 0, 0])[2]) >= 0: why.append("gravity_not_downward")
    if float(pinky.get("mass_kg", 0)) <= 0 or min(float(pinky.get("wheels", {}).get(k, 0)) for k in ("radius_m", "separation_m")) <= 0:
        why.append("pinky_mass_or_wheels_nonpositive")
    if float(cont.get("mass_kg", 0)) <= 0 or float(cont.get("friction", [0])[0]) <= 0:
        why.append("container_mass_or_friction_nonpositive")
    for arm, joints in omx.get("arms", {}).items():
        for joint, v in joints.items():
            if float(v.get("kp", 0)) <= 0 or float(v.get("force", 0)) <= 0: why.append(f"{arm}.{joint}.kp_or_force_nonpositive")
            if min(float(v.get(k, -1)) for k in ("kv", "damping", "armature")) < 0: why.append(f"{arm}.{joint}.passive_negative")
    record("physics_sanity", why)

    why, missing = [], list(spec.get("missing_physical_assets") or [])  # 3. physical assets.
    reg, cell = spec.get("registration", {}), spec.get("cell", {})
    if require_physical_assets:
        if missing: why.append("missing:" + ",".join(map(str, missing)))
        if not reg.get("site_from_cell"): why.append("site_from_cell_missing")
        if not env_adapter.SHA256_RE.fullmatch(str(cell.get("cell_equipment_sha256") or "")): why.append("cell_equipment_sha256_missing")
    elif missing: warnings.append("physical_assets_missing:" + ",".join(map(str, missing)))
    record("physical_assets", why)

    expected = env_adapter.build_parity_fingerprint(  # 4. parity.
        site_map_sha256=str(spec.get("site_map", {}).get("sha256") or ""), registration_sha256=reg.get("sha256"),
        has_cargo_tray=True, cargo_tray=pinky.get("cargo_tray"))
    record("parity_check", env_adapter.verify_parity(expected, spec.get("parity"))["reasons"])

    why = []  # 5. G1 route, S3 limits and arm-S reach.
    places = {p.get("id"): p for p in spec.get("site_map", {}).get("places", []) if isinstance(p, dict)}
    edges, arm_s = spec.get("site_map", {}).get("edges", []), cell.get("arm_bases_site", {}).get("arm_s", {}).get("pose_m")
    if require_g1_places:
        why.extend(f"place_{p}_missing" for p in G1_REQUIRED_PLACES if p not in places)
        if all(p in places for p in G1_REQUIRED_PLACES) and not (
                _reachable(places, edges, "C2", "S1") and _reachable(places, edges, "S1", "S3")):
            why.append("g1_route_disconnected")
        try: s3.validate_limits(cell.get("s3_limits", {}))
        except (KeyError, TypeError, ValueError): why.append("s3_limits_invalid")
        if arm_s is not None and "S3" in places:
            d = math.hypot(float(places["S3"]["x"]) - float(arm_s[0]), float(places["S3"]["y"]) - float(arm_s[1]))
            if not math.isfinite(d) or d > 0.45: why.append(f"arm_s_too_far:{d:.4f}m")
    record("g1_route_and_s3", why)

    audit = r2s.run_map_gate_audit(cell.get("preset", "v24-20261114-cad194"))  # 6. map gate.
    why = [str(item) for item in (audit.get("why") or [])]
    if audit.get("available") is True and not audit.get("ok"): why.append("map_gate_not_ok")
    if audit.get("available") is False: warnings.append("map_gate_unavailable")
    record("cell_map_gate", why)
    if audit.get("unconfirmed"): warnings.append(f"map_gate_unconfirmed:{len(audit['unconfirmed'])}")
    verdict = "refused" if any(not c["ok"] for c in checks.values()) else ("unconfirmed" if warnings else "verified")
    return {"schema": WORLD_VERIFY_SCHEMA, "world_id": spec.get("world_id"),
            "world_spec_sha256": spec.get("world_spec_sha256"),
            "generated_utc": datetime.now(timezone.utc).isoformat(), "verdict": verdict,
            "export_allowed": verdict != "refused", "claim_scope": "local_sim_contract_not_device_or_field",
            "checks": checks, "reasons": reasons, "warnings": warnings}


def _stage_bundle(spec: dict, *, bundle_dir: str | Path | None, handoff_dir: str | Path | None, staging: Path) -> Path:
    source = Path(bundle_dir) if bundle_dir else Path(handoff_dir) if handoff_dir else None
    if source is None: raise ValueError("export requires bundle_dir or handoff_dir with verified physical assets")
    sums = _read_sums(source) if handoff_dir else {}
    if handoff_dir: _verify_sums(source, sums)
    assets = _asset_paths(source, sums if handoff_dir else None)
    expected = {"site-registration.json": (assets["site_registration"], spec["registration"]["sha256"]),
                "cell-equipment.json.gz": (assets["cell_equipment"], spec["cell"]["cell_equipment_sha256"]),
                "site-map.json": (_site_map_path(source, sums), spec["site_map"]["sha256"])}
    if spec["cell"].get("site_equipment_sha256"):
        expected["site-equipment.json.gz"] = (assets["site_equipment"], spec["cell"]["site_equipment_sha256"])
    for name, (path, digest) in expected.items():
        if path is None or _sha(path.read_bytes()) != digest: raise ValueError(f"export refused: {name} missing or hash mismatch")
    data = staging / "data"
    data.mkdir(parents=True, exist_ok=True)
    for name, (path, _) in expected.items(): shutil.copyfile(path, data / name)
    return staging


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def export_sim_bundle(spec: dict, verification: dict, out_dir: str | Path, *,
                      bundle_dir: str | Path | None = None, handoff_dir: str | Path | None = None,
                      allow_unconfirmed: bool = True) -> dict:
    """Bind audited scene builders; refuse before touching out_dir on any failed gate."""
    if not isinstance(verification, dict) or verification.get("schema") != WORLD_VERIFY_SCHEMA or verification.get("verdict") == "refused":
        raise ValueError("export refused: verification refused or wrong schema")
    if verification.get("export_allowed") is not True or (not allow_unconfirmed and verification.get("verdict") == "unconfirmed"):
        raise ValueError("export refused: export_allowed false or unconfirmed")
    if verification.get("world_spec_sha256") != spec.get("world_spec_sha256") or spec.get("missing_physical_assets"):
        raise ValueError("export refused: verification mismatch or missing physical assets")
    if canonical_spec_sha256(spec) != spec.get("world_spec_sha256"): raise ValueError("export refused: spec hash mismatch")
    if canonical_physics_sha256(spec["physics"]) != spec["physics"].get("physics_sha256"):
        raise ValueError("export refused: physics hash mismatch")
    out = Path(out_dir).resolve()
    emitted: list[str] = []
    with tempfile.TemporaryDirectory(prefix="world-r2s-export-") as tmp:
        staging = _stage_bundle(spec, bundle_dir=bundle_dir, handoff_dir=handoff_dir, staging=Path(tmp) / "bundle")
        scene_src = Path(tmp) / "scene"
        report = build_isaac_site_scene.build(staging, scene_src)
        out.mkdir(parents=True, exist_ok=True)
        scene_out = out / "isaac" / "scene"
        scene_out.mkdir(parents=True, exist_ok=True)
        for path in sorted(scene_src.iterdir()):
            shutil.copyfile(path, scene_out / path.name)
            emitted.append(f"isaac/scene/{path.name}")
        h, ph = spec["world_spec_sha256"], spec["physics"]["physics_sha256"]
        _write_json(out / "isaac" / "isaac-export.json", {
            "schema": "rosy.world.isaac-export.v1", "world_spec_sha256": h, "physics_sha256": ph,
            "scene_builder": "build_isaac_site_scene.build", "scene_outputs": report["outputs"],
            "drive_unit_contract": spec["physics"]["isaac_drive_unit_contract"],
            "remote_isaac": {"module": "tools/remote/remote_isaac.py", "subcommand": "check",
                             "args": ["--scenario", "pinky-conveyor-roundtrip", "--config", "<isaac-config.json>",
                                      "--sha", "<isaac-config-sha256>"]}})
        emitted.append("isaac/isaac-export.json")
        _write_json(out / "mujoco" / "mujoco-export.json", {
            "schema": "rosy.world.mujoco-export.v1", "world_spec_sha256": h, "physics_sha256": ph,
            "physics_candidate": spec["physics"]["omx"]["candidate"],
            "scenes": ["world_s3_pickup_physics.Scene", "omx_two_arm_world.World"],
            "priority_rule": spec["physics"]["mujoco_priority_rule"],
            "priority_applies": spec["physics"]["omx"]["container"]["mujoco_priority_required"],
            "load_audit": {"command": ["python", "tools/sim/world_physics_smoke.py", "--xml", "<scene.xml>",
                                       "--steps", "200"], "expected_exit": 0}})
        emitted.append("mujoco/mujoco-export.json")
        source_map = _site_map_path(Path(bundle_dir) if bundle_dir else Path(handoff_dir), {}, spec["site_map"]["source"])
        map_bytes = source_map.read_bytes() if source_map and source_map.is_file() else b""
        (out / "gazebo").mkdir(parents=True, exist_ok=True)
        (out / "gazebo" / "site-map.json").write_bytes(map_bytes)
        _write_json(out / "gazebo" / "gazebo-export.json", {
            "schema": "rosy.world.gazebo-export.v1", "world_spec_sha256": h, "physics_sha256": ph,
            "site_map_sha256": _sha(map_bytes), "map_world": MAP_WORLD_REL,
            "map_world_sha256": _sha((HERE.parents[1] / MAP_WORLD_REL).read_bytes()),
            "s3_limits": spec["cell"]["s3_limits"],
            "bridge": {"module": "tools/sim/coupled_gazebo_bridge.py", "transport": "events"},
            "load_audit": {"command": ["gz", "sdf", "-k", MAP_WORLD_REL], "expected_exit": 0}})
        emitted.extend(["gazebo/site-map.json", "gazebo/gazebo-export.json"])
        _write_json(out / "coupled" / "coupled-g1-manifest.json", {
            "schema": "rosy.world.coupled-g1-manifest.v1", "controller": "CoupledSimController", "adr": "D-1088",
            "module": "tools/sim/coupled_sim_controller.py", "min_valid_rtf": 0.9, "stages": list(G1_STAGES),
            "world_spec_sha256": h, "physics_sha256": ph})
        emitted.append("coupled/coupled-g1-manifest.json")
    files = {rel: _sha((out / rel).read_bytes()) for rel in sorted(emitted)}
    manifest = {"schema": EXPORT_BUNDLE_SCHEMA, "world_spec_sha256": h, "physics_sha256": ph,
                "verdict": verification["verdict"], "files": files}
    _write_json(out / "export-manifest.json", manifest)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("spec", "verify", "export"):
        cmd = sub.add_parser(name)
        for flag in ("handoff", "bundle", "site-map", "spec", "verification", "out"):
            cmd.add_argument(f"--{flag}", type=Path)
        cmd.add_argument("--world-id", default="world_261026")
        if name == "verify": cmd.add_argument("--no-g1", action="store_true"); cmd.add_argument("--no-physical", action="store_true")
        if name == "export": cmd.add_argument("--require-verified", action="store_true")
    args = parser.parse_args(argv)
    cmd = args.cmd
    try:
        spec = _read_json(args.spec) if args.spec else None
        if spec is None and (args.handoff or args.bundle):
            spec = create_world_spec(world_id=args.world_id, handoff_dir=args.handoff,
                                     bundle_dir=args.bundle, site_map_path=args.site_map)
        if spec is None: raise ValueError(f"{cmd} requires --handoff, --bundle or --spec")
        verification = _read_json(args.verification) if args.verification else None
        if cmd == "spec":
            payload = spec
            if args.out: _write_json(args.out, payload)
        elif cmd == "verify":
            computed = verify_world_spec(spec, require_g1_places=not args.no_g1,
                                         require_physical_assets=not args.no_physical)
            if verification is not None and (
                verification.get("world_spec_sha256") != spec.get("world_spec_sha256")
                or verification.get("verdict") != computed.get("verdict")
            ):
                raise ValueError("supplied --verification does not match computed spec verification")
            payload = computed
            if args.out: _write_json(args.out, payload)
        else:
            verification = verification or verify_world_spec(spec)
            payload = export_sim_bundle(spec, verification, args.out, bundle_dir=args.bundle,
                                        handoff_dir=args.handoff, allow_unconfirmed=not args.require_verified)
        print(json.dumps({"cmd": cmd, "verdict": payload.get("verdict"),
                          "world_spec_sha256": payload.get("world_spec_sha256"), "reasons": payload.get("reasons", []),
                          "files": len(payload.get("files", {}))}, ensure_ascii=False, allow_nan=False))
        return 1 if cmd in ("verify", "export") and payload.get("verdict") == "refused" else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"cmd": cmd, "verdict": "refused", "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
