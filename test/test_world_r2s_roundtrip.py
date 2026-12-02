"""D-1094: fail-closed World spec/verify/export and honest roundtrip evidence gates.

Synthetic handoffs keep these tests host-only; no real device, GPU or Windows path is used.
"""
from __future__ import annotations

import gzip
import hashlib
import inspect
import json
import math
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _rel in ("tools/sim", "applications/world", "operations/fleet", "contracts/foundation"):
    _p = str(ROOT / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_bundle  # noqa: E402
import omx_physics  # noqa: E402
import world_physics_smoke  # noqa: E402
import world_r2s_pipeline as pipe  # noqa: E402
import world_sim_roundtrip as rt  # noqa: E402

CANDIDATE = "servo-antijitter-20261112"
SITE_CAD = json.loads((ROOT / "middleware/perception/map/map_world_261026/meshes/road_lines.json").read_text())["source_sha256"]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _handoff(base: Path, *, registration: bool = True, cell: bool = True, site_equipment: bool = True) -> Path:
    """A minimal verified handoff: geometry, site map, registration and R08 cell."""
    root = base
    (root / "equipment").mkdir(parents=True, exist_ok=True)
    for rel in ("site-map", "isaac/calibration/frames"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    places = [
        {"id": "C2", "kind": "charge", "x": -0.19, "y": 0.47, "yaw": -1.5708},
        {"id": "S1", "kind": "stop", "x": -0.687, "y": -0.126, "yaw": None},
        {"id": "S3", "kind": "stop", "x": 0.745, "y": -0.207, "yaw": 3.141592},
        {"id": "S5", "kind": "stop", "x": 0.91, "y": -0.476, "yaw": None},
        {"id": "J_out", "kind": "junction", "x": -0.687, "y": -0.246, "yaw": None},
    ]
    edges = [{"from": "C2", "to": "S1", "direction": "one_way"},
             {"from": "S1", "to": "S3", "direction": "one_way"},
             {"from": "S3", "to": "S5", "direction": "one_way"},
             {"from": "S5", "to": "J_out", "direction": "one_way"}]
    envelope = {"version": 7, "sha256": "0" * 64,
                "map": {"schema": "rosy.site_map/1", "map_id": "world_261026",
                        "places": places, "edges": edges, "turn_bans": []}}
    map_bytes = (json.dumps(envelope, ensure_ascii=False) + "\n").encode()
    (root / "site-map/world_261026_v7_active.json").write_bytes(map_bytes)
    (root / "site-map/world_261026_v7_map.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    cell_doc = {"schema": "rosy.world.meshes.v1", "source": "test", "layout_sha256": "a" * 64, "names": ["part_0"],
                "chunks": [{"positions": [0.0, 0.0, 0.0, 0.01, 0.0, 0.0, 0.0, 0.01, 0.0], "color": [0.5, 0.5, 0.5]}]}
    cell_bytes = gzip.compress(json.dumps(cell_doc).encode(), mtime=0)
    if cell:
        (root / "equipment/cell-equipment.json.gz").write_bytes(cell_bytes)
    if site_equipment:
        (root / "equipment/site-equipment.json.gz").write_bytes(gzip.compress(json.dumps(cell_doc).encode(), mtime=0))
    reg = {"schema": "rosy.world.registration-check.v1", "status": "candidate", "basis": "archived-cad",
           "bundle": {"site_map_id": "world_261026", "site_map_version": 7, "site_map_sha256": _sha(map_bytes),
                      "site_cad_sha256": SITE_CAD, "cell_layout_sha256": cell_doc["layout_sha256"],
                      "cell_model_sha256": _sha(cell_bytes)},
           "source": "test", "errors": [], "site_from_cell": {"yaw_rad": -math.pi / 2, "translation_m": [0.793, 0.355, 0.0]}}
    if registration:
        (root / "equipment/site-registration.json").write_text(json.dumps(reg, indent=1) + "\n", encoding="utf-8")
    geom = {"schema": "rosy.world.geometry-check.v1", "preset": "v24-20261114-cad194",
            "layout_sha256": cell_doc["layout_sha256"], "plate_inner_gap_mm": 194.0,
            "arm_axes_m": {"arm_a": [0.077, -0.16675, 0.084], "arm_b": [0.077, 0.16975, 0.084]}}
    (root / "isaac/geometry-check.json").write_text(json.dumps(geom) + "\n", encoding="utf-8")
    (root / "isaac/calibration/check.json").write_text("{}\n", encoding="utf-8")
    (root / "isaac/isaac-overview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (root / "isaac/calibration/frames/top.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    sums = [f"{_sha(p.read_bytes())}  {p.relative_to(root).as_posix()}"
            for p in sorted(root.rglob("*")) if p.is_file() and p.name != "SHA256SUMS.txt"]
    (root / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return root


def _spec(root: Path) -> dict:
    return pipe.create_world_spec(world_id="world_261026", handoff_dir=root)


def _rehash(spec: dict) -> dict:
    spec["physics"]["physics_sha256"] = pipe.canonical_physics_sha256(spec["physics"])
    spec["world_spec_sha256"] = pipe.canonical_spec_sha256(spec)
    return spec


def _evidence(spec: dict, **overrides: object) -> dict:
    base = {"backend": "mujoco", "world_spec_sha256": spec["world_spec_sha256"],
            "physics_sha256": spec["physics"]["physics_sha256"], "parity": spec["parity"], "rtf": 1.0,
            "stages": list(pipe.G1_STAGES),
            "s3_stop": {"pose_m": [0.745, -0.207, 3.141592], "yaw_rad": 3.141592},
            "contact": {"held_by_both": True, "lift_mm": 25.0, "settled_s": 0.4},
            "contact_claim": "mujoco_geometry_and_contact_candidate"}
    base.update(overrides)
    return base


def test_spec_determinism_and_omx_physics_parity(tmp_path: Path) -> None:
    root = _handoff(tmp_path / "handoff")
    first, second = _spec(root), _spec(root)
    assert first["world_spec_sha256"] == second["world_spec_sha256"]
    assert first["generated_utc"] != second["generated_utc"] or first["world_spec_sha256"] == second["world_spec_sha256"]
    assert first["missing_physical_assets"] == []
    expected = omx_physics.Physics(CANDIDATE)
    for arm in ("arm_s", "arm_a", "arm_b"):
        for joint in ("joint1", "joint2", "joint3", "joint4", "joint5", "gripper_joint_1"):
            for key in ("kp", "kv", "damping", "armature", "frictionloss", "force"):
                value = expected.joint(arm, joint).get(key)
                if value is not None:
                    assert first["physics"]["omx"]["arms"][arm][joint][key] == value
    assert first["physics"]["omx"]["gravity_hold"] == expected.gravity_hold()
    assert first["physics"]["omx"]["container"]["mass_kg"] == expected.container()["mass"]
    assert first["physics"]["omx"]["physics_source"] == expected.doc["candidates"][CANDIDATE].get("source", "")
    assert first["physics"]["pinky"]["mass_kg"] == 1.45
    assert first["physics"]["pinky"]["source"] == "urdf_nominal"
    assert pipe.canonical_spec_sha256(first) == first["world_spec_sha256"]


def test_verify_passes_on_navigable_style_handoff(tmp_path: Path) -> None:
    spec = _spec(_handoff(tmp_path / "handoff"))
    result = pipe.verify_world_spec(spec)
    assert result["verdict"] in ("verified", "unconfirmed")
    assert result["export_allowed"] is True
    assert result["reasons"] == []
    assert set(result["checks"]) == {"schema_and_hash", "physics_sanity", "physical_assets",
                                     "parity_check", "g1_route_and_s3", "cell_map_gate"}
    assert all(check["ok"] for check in result["checks"].values())


@pytest.mark.parametrize("mutant", ["negative_mass", "nan", "missing_s3", "bad_spec_hash",
                                    "missing_registration", "zero_friction"])
def test_verify_refuses_six_mutants(tmp_path: Path, mutant: str) -> None:
    root = _handoff(tmp_path / "handoff", registration=mutant != "missing_registration")
    spec = _spec(root)
    if mutant == "negative_mass":
        spec["physics"]["pinky"]["mass_kg"] = -1.0
        _rehash(spec)
    elif mutant == "nan":
        spec["physics"]["omx"]["arms"]["arm_s"]["joint1"]["kp"] = float("nan")
    elif mutant == "missing_s3":
        spec["site_map"]["places"] = [p for p in spec["site_map"]["places"] if p["id"] != "S3"]
        _rehash(spec)
    elif mutant == "bad_spec_hash":
        spec["world_spec_sha256"] = "0" * 64
    elif mutant == "zero_friction":
        spec["physics"]["omx"]["container"]["friction"][0] = 0.0
        _rehash(spec)
    result = pipe.verify_world_spec(spec)
    assert result["verdict"] == "refused"
    assert result["export_allowed"] is False
    assert result["reasons"]


def test_export_refuses_before_writing_files(tmp_path: Path) -> None:
    root = _handoff(tmp_path / "no-registration", registration=False)
    spec = _spec(root)
    refused = pipe.verify_world_spec(spec)
    assert refused["verdict"] == "refused"
    out = tmp_path / "must-not-exist"
    with pytest.raises(ValueError):
        pipe.export_sim_bundle(spec, refused, out, handoff_dir=root)
    assert not out.exists()
    good = _spec(_handoff(tmp_path / "good"))
    forged = pipe.verify_world_spec(good)
    forged["verdict"] = "refused"
    with pytest.raises(ValueError):
        pipe.export_sim_bundle(good, forged, out, handoff_dir=tmp_path / "good")
    assert not out.exists()


def test_export_deterministic_sha256_across_two_runs(tmp_path: Path) -> None:
    root = _handoff(tmp_path / "handoff")
    spec = _spec(root)
    verification = pipe.verify_world_spec(spec)
    assert verification["export_allowed"] is True
    first = pipe.export_sim_bundle(spec, verification, tmp_path / "a", handoff_dir=root)
    second = pipe.export_sim_bundle(spec, verification, tmp_path / "b", handoff_dir=root)
    assert first["files"] == second["files"]
    assert (tmp_path / "a/isaac/scene/world_261026.usda").is_file()
    assert json.loads((tmp_path / "a/coupled/coupled-g1-manifest.json").read_text())["min_valid_rtf"] == 0.9
    assert json.loads((tmp_path / "a/coupled/coupled-g1-manifest.json").read_text())["stages"] == list(pipe.G1_STAGES)


def test_roundtrip_stub_and_claim_scope_gates(tmp_path: Path) -> None:
    spec = _spec(_handoff(tmp_path / "handoff"))
    stub = rt.compare_roundtrip(spec, [_evidence(spec, evidence_kind="contract_stub")])
    assert stub["overall_verdict"] == "contract_pass_physics_pending"
    assert stub["contact_claim"] == "not_evaluated"
    assert all(run["contact"]["claim"] == "not_evaluated" for run in stub["runs"])
    for claim in ("physx_accepted",):
        result = rt.compare_roundtrip(spec, [_evidence(spec, contact_claim=claim)])
        assert result["overall_verdict"] == "rejected"
    assert rt.compare_roundtrip(spec, [_evidence(spec, real_accepted=True)])["overall_verdict"] == "rejected"
    real = {**_evidence(spec), "backend": "real", "adapter": "real", "real_accepted": True}
    assert rt.compare_roundtrip(spec, [], real_evidence=real)["real_accepted"] is True
    assert rt.compare_roundtrip(spec, [_evidence(spec)])["real_accepted"] is False


def test_roundtrip_rtf_and_hash_gates(tmp_path: Path) -> None:
    spec = _spec(_handoff(tmp_path / "handoff"))
    slow = rt.compare_roundtrip(spec, [_evidence(spec, rtf=0.85)])
    assert slow["inconclusive"] is True and slow["runs"][0]["status"] == "inconclusive"
    assert slow["overall_verdict"] == "inconclusive"
    tampered = rt.compare_roundtrip(spec, [_evidence(spec, world_spec_sha256="f" * 64)])
    assert tampered["overall_verdict"] == "rejected"
    assert rt.compare_roundtrip(spec, [_evidence(spec)])["runs"][0]["s3_stop"]["in_bounds"] is True
    assert rt.compare_roundtrip(spec, [_evidence(spec)])["gaps"][0]["tier"] == "M"


@pytest.mark.skipif("xml_path" not in inspect.signature(world_physics_smoke.run).parameters,
                    reason="world_physics_smoke --xml is wired by the sibling slice")
def test_physics_smoke_xml_path_exit_codes(tmp_path: Path) -> None:
    summary, code = world_physics_smoke.run(1, xml_path=tmp_path / "missing.xml")
    assert code in (3, 4)
    assert summary["ok"] is False
    if code == 4:
        assert summary["scene"] == str(tmp_path / "missing.xml")


def test_build_bundle_wiring_and_sums(tmp_path: Path) -> None:
    if "world_spec" not in inspect.signature(build_bundle.build).parameters:
        pytest.skip("build_bundle wiring is owned by the sibling slice")
    inputs = _handoff(tmp_path / "handoff")
    spec = _spec(inputs)
    verification = pipe.verify_world_spec(spec)
    audit_doc = {"schema": "rosy.world.load-audit.v1", "world_spec_sha256": spec["world_spec_sha256"],
                 "static_verdict": "passed", "runtime_verdict": "pending_lab_hosts"}
    report = rt.compare_roundtrip(spec, [_evidence(spec)])
    paths = {}
    for name, payload in (("spec", spec), ("verification", verification), ("audit", audit_doc), ("report", report)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        paths[name] = path
    out = build_bundle.build(inputs, tmp_path / "bundle-out", None,
                             world_spec=paths["spec"], world_verification=paths["verification"],
                             load_audit=paths["audit"], roundtrip_report=paths["report"])
    for name in ("world-spec.json", "world-verification.json", "load-audit.json", "r2s-s2r-report.json"):
        assert (out / "data" / name).is_file()
    manifest = json.loads((out / "manifest.json").read_text())
    assert set(manifest["r2s_s2r"]) == {"world_spec", "world_verification", "load_audit", "roundtrip_report"}
    sums = (out / "SHA256SUMS.txt").read_text()
    for name in ("world-spec.json", "world-verification.json", "load-audit.json", "r2s-s2r-report.json"):
        assert _sha((out / "data" / name).read_bytes()) in sums
    bad_audit = tmp_path / "bad-audit.json"
    bad_audit.write_text(json.dumps({**audit_doc, "world_spec_sha256": _sha(b"mismatch")}), encoding="utf-8")
    with pytest.raises(ValueError, match="share the same world_spec_sha256"):
        build_bundle.build(inputs, tmp_path / "bundle-bad", None, world_spec=paths["spec"], load_audit=bad_audit)


def test_roundtrip_p1_hardening_regressions(tmp_path: Path) -> None:
    root = _handoff(tmp_path / "handoff")
    spec = _spec(root)

    # 1. Unlisted registration file in SHA256SUMS.txt must be treated as missing.
    sums_path = root / "SHA256SUMS.txt"
    sums_path.write_text(
        "\n".join(l for l in sums_path.read_text().splitlines() if "site-registration.json" not in l) + "\n",
        encoding="utf-8",
    )
    unlisted = _spec(root)
    assert "equipment/site-registration.json" in unlisted["missing_physical_assets"]
    assert pipe.verify_world_spec(unlisted)["verdict"] == "refused"

    # 2. Tampered spec (negative mass keeping old hash) and empty evidence hashes are rejected.
    bad_spec = json.loads(json.dumps(spec))
    bad_spec["physics"]["omx"]["container"]["mass_kg"] = -0.1
    assert rt.compare_roundtrip(bad_spec, [_evidence(spec)])["overall_verdict"] == "rejected"
    assert rt.compare_roundtrip(spec, [_evidence(spec, world_spec_sha256="")])["overall_verdict"] == "rejected"

    # 3. Non-Isaac backend claiming physx_accepted and stub real_evidence are rejected.
    assert rt.compare_roundtrip(spec, [_evidence(spec, backend="coupled", contact_claim="physx_accepted")])["overall_verdict"] == "rejected"
    real_stub = {**_evidence(spec), "backend": "real", "adapter": "real", "evidence_kind": "contract_stub", "real_accepted": True}
    stub_real_rep = rt.compare_roundtrip(spec, [], real_evidence=real_stub)
    assert stub_real_rep["real_accepted"] is False and stub_real_rep["overall_verdict"] == "rejected"

    # 4. Missing RTF -> inconclusive; low RTF -> contact gap stays open; out-of-bounds S3 blocks simulation_passed.
    no_rtf = dict(_evidence(spec))
    no_rtf.pop("rtf")
    no_rtf_rep = rt.compare_roundtrip(spec, [no_rtf])
    assert no_rtf_rep["inconclusive"] is True and no_rtf_rep["overall_verdict"] == "inconclusive"
    assert no_rtf_rep["gaps"][0]["state"] == "open"
    bad_s3 = rt.compare_roundtrip(spec, [_evidence(spec, s3_stop={"pose_m": [0.0, 0.0, 0.0], "yaw_rad": 0.0})])
    assert bad_s3["stage_matrix"]["s3_stop"]["mujoco"] == "fail"
    assert bad_s3["overall_verdict"] != "simulation_passed"


def test_roundtrip_factory_receipts_and_real_site_snapshot_adapters(tmp_path: Path) -> None:
    import bridge_real_fleet  # noqa: PLC0415

    handoff = _handoff(tmp_path / "handoff")
    spec = _spec(handoff)
    site_sha = spec["site_map"]["sha256"]

    # Build valid 7-stage factory receipts bundle
    fdir = tmp_path / "factory-run"
    (fdir / "ev").mkdir(parents=True)
    rows = []
    for stage in pipe.G1_STAGES:
        ev_file = fdir / "ev" / f"{stage}-0.json"
        payload = {"pose_m": [0.745, -0.207, 3.141592]} if stage == "s3_stop" else {"ok": True}
        raw = (json.dumps(payload) + "\n").encode()
        ev_file.write_bytes(raw)
        rows.append({
            "schema": "rosy.factory-flow.receipt.v1",
            "run_id": "run-2026-12-01-m2",
            "task_id": "task-1094",
            "robot_id": "rosy_45",
            "cargo_id": "cargo-r08-1",
            "site_map_sha256": site_sha,
            "stage": stage,
            "status": "pass",
            "evidence": [{"path": f"ev/{stage}-0.json", "sha256": _sha(raw)}],
        })
    rpath = fdir / "receipts.json"
    rpath.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")

    # Missing RTF -> inconclusive; valid RTF + contact -> simulation_passed
    ev_no_rtf = rt.evidence_from_factory_receipts(rpath, spec)
    assert ev_no_rtf["rtf"] == 0.0 and ev_no_rtf["s3_stop"]["pose_m"] == [0.745, -0.207, 3.141592]
    assert rt.compare_roundtrip(spec, [ev_no_rtf])["overall_verdict"] == "inconclusive"

    ev_pass = rt.evidence_from_factory_receipts(
        rpath, spec, rtf=1.05,
        contact={"held_by_both": True, "lift_mm": 24.0, "settled_s": 0.4},
        contact_claim="mujoco_geometry_and_contact_candidate",
    )
    assert rt.compare_roundtrip(spec, [ev_pass])["overall_verdict"] == "simulation_passed"

    # Mismatched site_map_sha256 (non-placeholder) in receipts -> rejected
    bad_rows = [{**row, "site_map_sha256": _sha(b"other-site-map")} for row in rows]
    bad_rpath = fdir / "bad_receipts.json"
    bad_rpath.write_text(json.dumps(bad_rows) + "\n", encoding="utf-8")
    assert rt.compare_roundtrip(spec, [rt.evidence_from_factory_receipts(bad_rpath, spec, rtf=1.0)])["overall_verdict"] == "rejected"

    # Real-site snapshot adapter: default stages=[] keeps real_accepted=False; 7 stages + matching parity accepts
    snap = bridge_real_fleet.fleet_state_to_world_state(
        {"robots": [{"robot_id": "rosy_45", "online": True, "state_age_s": 1,
                     "state": {"pose": {"x": 0.745, "y": -0.207, "yaw": 3.141592}}}]},
        site_map_sha256=site_sha,
        active_map={"sha256": site_sha, "version": 7},
    )
    assert snap is not None
    snap_path = tmp_path / "real-site.json"
    snap_path.write_text(json.dumps(snap) + "\n", encoding="utf-8")
    real_ev = rt.evidence_from_real_site_snapshot(snap_path, spec)
    assert rt.compare_roundtrip(spec, [ev_pass], real_evidence=real_ev)["real_accepted"] is False
    real_full = rt.evidence_from_real_site_snapshot(snap_path, spec, stages=list(pipe.G1_STAGES))
    assert rt.compare_roundtrip(spec, [ev_pass], real_evidence=real_full)["real_accepted"] is True
