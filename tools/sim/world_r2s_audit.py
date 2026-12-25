"""Three-engine static & runtime load audit for ROSY World export bundles (D-1094).

    python tools/sim/world_r2s_audit.py --export-dir <dir> [--spec <spec.json>] \
        [--run-engines] [--mujoco-xml <path>] [--isaac-receipt <path>] [--out <audit.json>]

Validates export-manifest integrity, Gazebo SDF world structure, Isaac USDA units/physics,
and MuJoCo contact-priority contracts statically on any host, and optionally invokes native
engine checks when running on a configured lab host.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import omx_physics  # noqa: E402

LOAD_AUDIT_SCHEMA = "rosy.world.load-audit.v1"
M2_SUMMARY_SCHEMA = "rosy.world.m2-summary.v1"
EXPORT_BUNDLE_SCHEMA = "rosy.world.export-bundle.v1"
_PASS_STATUSES = frozenset({"pass", "passed", "ok"})


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {token}")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: expected JSON object")
    return doc


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return path


def _audit_manifest(export_dir: Path, spec: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    manifest_path = export_dir / "export-manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "reasons": ["missing_export_manifest"]}, None
    try:
        manifest = _read_json(manifest_path)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reasons": [f"invalid_export_manifest:{exc}"]}, None

    reasons: list[str] = []
    if manifest.get("schema") != EXPORT_BUNDLE_SCHEMA:
        reasons.append("invalid_manifest_schema")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        reasons.append("missing_manifest_files")
        files = {}

    for rel, expected_sha in files.items():
        target = (export_dir / rel).resolve()
        try:
            target.relative_to(export_dir.resolve())
        except ValueError:
            reasons.append(f"escape_path:{rel}")
            continue
        if not target.is_file():
            reasons.append(f"missing_file:{rel}")
        elif _sha(target.read_bytes()) != expected_sha:
            reasons.append(f"hash_mismatch:{rel}")

    spec_sha = manifest.get("world_spec_sha256")
    phys_sha = manifest.get("physics_sha256")
    if isinstance(spec, dict):
        if spec.get("world_spec_sha256") != spec_sha:
            reasons.append("spec_world_sha_mismatch")
        if spec.get("physics", {}).get("physics_sha256") != phys_sha:
            reasons.append("spec_physics_sha_mismatch")

    for rel in (
        "isaac/isaac-export.json",
        "mujoco/mujoco-export.json",
        "gazebo/gazebo-export.json",
        "coupled/coupled-g1-manifest.json",
    ):
        sub_path = export_dir / rel
        if not sub_path.is_file():
            reasons.append(f"missing_meta:{rel}")
            continue
        try:
            sub_doc = _read_json(sub_path)
        except (OSError, ValueError) as exc:
            reasons.append(f"invalid_meta:{rel}:{exc}")
            continue
        if sub_doc.get("world_spec_sha256") != spec_sha or sub_doc.get("physics_sha256") != phys_sha:
            reasons.append(f"meta_digest_mismatch:{rel}")

    return {"ok": not reasons, "reasons": reasons, "file_count": len(files)}, manifest


def _audit_gazebo(export_dir: Path, *, run_engines: bool) -> dict[str, Any]:
    reasons: list[str] = []
    world_rel = ""
    try:
        gz_meta = _read_json(export_dir / "gazebo" / "gazebo-export.json")
        world_rel = str(gz_meta.get("map_world") or "")
        world_path = (REPO_ROOT / world_rel).resolve()
        world_path.relative_to(REPO_ROOT.resolve())
        if not world_path.is_file():
            reasons.append("missing_map_world")
        elif _sha(world_path.read_bytes()) != gz_meta.get("map_world_sha256"):
            reasons.append("map_world_sha_mismatch")
        else:
            root = ET.fromstring(world_path.read_text(encoding="utf-8"))
            if root.tag != "sdf":
                reasons.append("not_sdf_root")
            world_el = root.find("world")
            if world_el is None or not world_el.attrib.get("name"):
                reasons.append("missing_world_element")
            else:
                plugins = [el.attrib.get("filename", "") for el in world_el.findall("plugin")]
                if not any("gz-sim-physics-system" in fn for fn in plugins):
                    reasons.append("missing_gz_physics_plugin")
                ground = next((m for m in world_el.findall("model") if m.attrib.get("name") == "ground_plane"), None)
                if ground is None or ground.find("./link/collision") is None:
                    reasons.append("missing_ground_plane_collision")
    except (OSError, ValueError, ET.ParseError) as exc:
        reasons.append(f"gazebo_parse_error:{exc}")

    runtime_status = "skipped_unavailable"
    runtime_detail = "disabled"
    if run_engines:
        gz_bin = shutil.which("gz")
        if gz_bin and not reasons:
            res = subprocess.run([gz_bin, "sdf", "-k", str((REPO_ROOT / world_rel).resolve())],
                                 capture_output=True, text=True, check=False)
            runtime_status = "passed" if res.returncode == 0 else "failed"
            runtime_detail = (res.stdout or res.stderr or f"exit={res.returncode}").strip()[:300]
        else:
            runtime_detail = "gz_unavailable" if not gz_bin else "blocked_by_static_error"
    return {"static_ok": not reasons, "reasons": reasons, "runtime_status": runtime_status, "runtime_detail": runtime_detail}


def _audit_isaac(export_dir: Path, spec_sha: str | None, *, candidate: str, isaac_receipt: Path | None) -> dict[str, Any]:
    reasons: list[str] = []
    try:
        meta = _read_json(export_dir / "isaac" / "isaac-export.json")
        scene_manifest = _read_json(export_dir / "isaac" / "scene" / "manifest.json")
        outputs = meta.get("scene_outputs")
        if not isinstance(outputs, dict) or "world_261026.usda" not in outputs:
            reasons.append("missing_world_261026_usda")
            outputs = outputs if isinstance(outputs, dict) else {}
        if not isinstance(scene_manifest, dict):
            reasons.append("invalid_scene_manifest")
        for name, expected_sha in outputs.items():
            usda_path = export_dir / "isaac" / "scene" / name
            if not usda_path.is_file():
                reasons.append(f"missing_usda:{name}")
                continue
            raw = usda_path.read_bytes()
            if _sha(raw) != expected_sha:
                reasons.append(f"usda_sha_mismatch:{name}")
                continue
            text = raw.decode("utf-8", errors="replace")
            if not text.startswith("#usda 1.0") or "metersPerUnit = 1" not in text or 'upAxis = "Z"' not in text:
                reasons.append(f"usda_header_or_units_invalid:{name}")
            if name == "world_261026.usda" and ("def PhysicsScene" not in text or "PhysicsCollisionAPI" not in text):
                reasons.append("usda_missing_physics_or_collision")

        phys = omx_physics.Physics(candidate)
        for arm in omx_physics.ARMS:
            for joint in omx_physics.JOINTS:
                row = phys.joint(arm, joint)
                for key in ("kp", "kv", "damping", "force"):
                    val = row.get(key)
                    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
                        reasons.append(f"nonfinite:{arm}.{joint}.{key}")
                if float(row.get("force", 0.0)) <= 0 or float(row.get("kp", -1.0)) < 0 or float(row.get("damping", -1.0)) < 0:
                    reasons.append(f"invalid_gain_or_force:{arm}.{joint}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reasons.append(f"isaac_audit_error:{exc}")

    runtime_status = "skipped_unavailable"
    runtime_detail = "no_isaac_receipt"
    if isaac_receipt is not None:
        try:
            rec = _read_json(isaac_receipt)
            passed = rec.get("passed") is True or rec.get("ok") is True or rec.get("status") in _PASS_STATUSES
            rec_sha = rec.get("world_spec_sha256")
            if passed and (rec_sha is None or rec_sha == spec_sha):
                runtime_status, runtime_detail = "passed", "isaac_receipt_passed"
            else:
                runtime_status = "failed"
                runtime_detail = "spec_sha_mismatch" if rec_sha not in (None, spec_sha) else "isaac_receipt_failed"
        except (OSError, ValueError) as exc:
            runtime_status, runtime_detail = "failed", f"invalid_isaac_receipt:{exc}"
    return {"static_ok": not reasons, "reasons": reasons, "runtime_status": runtime_status, "runtime_detail": runtime_detail}


def _audit_mujoco(export_dir: Path, *, run_engines: bool, mujoco_xml: Path | None) -> tuple[dict[str, Any], str]:
    reasons: list[str] = []
    candidate = "servo-antijitter-20261112"
    try:
        meta = _read_json(export_dir / "mujoco" / "mujoco-export.json")
        candidate = str(meta.get("physics_candidate") or candidate)
        for rel in ("tools/sim/world_s3_pickup_physics.py", "tools/sim/omx_two_arm_world.py"):
            if not (REPO_ROOT / rel).is_file():
                reasons.append(f"missing_scene_module:{rel}")
        container = omx_physics.Physics(candidate).container()
        expected_priority = float(container["friction"][0]) < 1.0
        if bool(meta.get("priority_applies")) != expected_priority:
            reasons.append("priority_applies_mismatch")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reasons.append(f"mujoco_audit_error:{exc}")

    runtime_status = "skipped_unavailable"
    runtime_detail = "disabled"
    if run_engines:
        if mujoco_xml is None:
            runtime_detail = "no_mujoco_xml"
        else:
            res = subprocess.run(
                [sys.executable, str(HERE / "world_physics_smoke.py"), "--xml", str(mujoco_xml), "--steps", "200"],
                capture_output=True, text=True, check=False,
            )
            if res.returncode == 0:
                runtime_status, runtime_detail = "passed", "smoke_passed"
            elif res.returncode == 3:
                runtime_status, runtime_detail = "skipped_unavailable", "mujoco_unavailable"
            else:
                runtime_status, runtime_detail = "failed", (res.stdout or res.stderr or f"exit={res.returncode}").strip()[:300]
    return (
        {"static_ok": not reasons, "reasons": reasons, "runtime_status": runtime_status, "runtime_detail": runtime_detail},
        candidate,
    )


def audit_export_bundle(
    export_dir: Path,
    *,
    spec: dict[str, Any] | None = None,
    run_engines: bool = False,
    mujoco_xml: Path | None = None,
    isaac_receipt: Path | None = None,
) -> dict[str, Any]:
    """Run static integrity checks and optional native 3-engine runtime checks on an export directory."""
    manifest_check, manifest = _audit_manifest(export_dir, spec)
    spec_sha = manifest.get("world_spec_sha256") if isinstance(manifest, dict) else None
    phys_sha = manifest.get("physics_sha256") if isinstance(manifest, dict) else None

    mujoco_res, candidate = _audit_mujoco(export_dir, run_engines=run_engines, mujoco_xml=mujoco_xml)
    gazebo_res = _audit_gazebo(export_dir, run_engines=run_engines)
    isaac_res = _audit_isaac(export_dir, spec_sha, candidate=candidate, isaac_receipt=isaac_receipt)
    engines = {"gazebo": gazebo_res, "isaac": isaac_res, "mujoco": mujoco_res}

    static_verdict = "passed" if manifest_check["ok"] and all(e["static_ok"] for e in engines.values()) else "failed"
    statuses = [e["runtime_status"] for e in engines.values()]
    if any(s == "failed" for s in statuses):
        runtime_verdict = "failed"
    elif all(s == "passed" for s in statuses):
        runtime_verdict = "passed"
    else:
        runtime_verdict = "pending_lab_hosts"
    claim_scope = (
        "three_engine_load_audit_not_device"
        if static_verdict == "passed" and runtime_verdict == "passed"
        else "static_export_audit_only"
    )
    return {
        "schema": LOAD_AUDIT_SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "world_spec_sha256": spec_sha,
        "physics_sha256": phys_sha,
        "manifest_check": manifest_check,
        "engines": engines,
        "static_verdict": static_verdict,
        "runtime_verdict": runtime_verdict,
        "claim_scope": claim_scope,
    }


def run_m2_pipeline(
    handoff_dir: Path,
    out_dir: Path,
    *,
    world_id: str = "world_261026",
    run_engines: bool = False,
    mujoco_backend: str = "auto",
    s3_physics_scene: bool = False,
    mujoco_xml: Path | None = None,
    isaac_receipt: Path | None = None,
    factory_receipts: Path | None = None,
    factory_rtf: float | None = None,
    real_snapshot: Path | None = None,
    require_verified: bool = False,
) -> dict[str, Any]:
    """Run spec -> verify -> export -> 3-engine audit -> live loop -> roundtrip -> bundle in one call."""
    world_app = str((REPO_ROOT / "applications" / "world").resolve())
    if world_app not in sys.path:
        sys.path.insert(0, world_app)
    import build_bundle  # noqa: PLC0415
    import coupled_sim_live_loop as live_loop  # noqa: PLC0415
    import world_r2s_pipeline as pipeline  # noqa: PLC0415
    import world_sim_roundtrip as roundtrip  # noqa: PLC0415

    handoff = handoff_dir.expanduser().resolve()
    out = out_dir.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    spec = pipeline.create_world_spec(world_id=world_id, handoff_dir=handoff)
    spec_path = _write_json(out / "spec.json", spec)
    verification = pipeline.verify_world_spec(spec)
    verify_path = _write_json(out / "verify.json", verification)
    if verification["verdict"] == "refused" or (require_verified and verification["verdict"] != "verified"):
        raise ValueError(f"world spec verification rejected ({verification['verdict']}): {verification.get('reasons')}")

    export_dir = out / "export"
    export_manifest = pipeline.export_sim_bundle(
        spec, verification, export_dir, handoff_dir=handoff, allow_unconfirmed=not require_verified,
    )
    audit_report = audit_export_bundle(
        export_dir, spec=spec, run_engines=run_engines, mujoco_xml=mujoco_xml, isaac_receipt=isaac_receipt,
    )
    audit_path = _write_json(out / "load-audit.json", audit_report)

    live_receipt = live_loop.run_live_loop_rehearsal(
        work_dir=out / "live-loop",
        site_map_sha256=spec["site_map"]["sha256"],
        world_spec_sha256=spec["world_spec_sha256"],
        physics_sha256=spec["physics"]["physics_sha256"],
        s3_limits=spec["cell"]["s3_limits"],
        mujoco_backend=mujoco_backend,
        s3_physics_scene=s3_physics_scene,
    )
    live_path = _write_json(out / "live-loop-receipt.json", live_receipt)

    evidences: list[dict[str, Any]] = [live_receipt]
    if factory_receipts is not None:
        evidences.append(roundtrip.evidence_from_factory_receipts(factory_receipts, spec, rtf=factory_rtf))
    real_ev = roundtrip.evidence_from_real_site_snapshot(real_snapshot, spec) if real_snapshot is not None else None
    report = roundtrip.compare_roundtrip(
        spec, evidences, real_evidence=real_ev, verification=verification, export_manifest=export_manifest,
    )
    report_path = _write_json(out / "r2s-s2r-report.json", report)

    bundle_dir = build_bundle.build(
        handoff, out / "bundle", None,
        world_spec=spec_path, world_verification=verify_path, load_audit=audit_path, roundtrip_report=report_path,
    )
    summary = {
        "schema": M2_SUMMARY_SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "world_spec_sha256": spec["world_spec_sha256"],
        "physics_sha256": spec["physics"]["physics_sha256"],
        "spec_verdict": verification["verdict"],
        "static_audit_verdict": audit_report["static_verdict"],
        "runtime_audit_verdict": audit_report["runtime_verdict"],
        "coupled_verdict": live_receipt["overall_verdict"],
        "roundtrip_verdict": report["overall_verdict"],
        "contact_claim": report["contact_claim"],
        "real_accepted": report["real_accepted"],
        "claim_scope": report["claim_scope"],
        "artifacts": {
            "spec": spec_path.name,
            "verify": verify_path.name,
            "export": export_dir.name,
            "load_audit": audit_path.name,
            "live_loop_receipt": live_path.name,
            "roundtrip_report": report_path.name,
            "bundle": bundle_dir.name,
        },
    }
    _write_json(out / "m2-summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ROSY World three-engine load audit and M2 orchestration."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--export-dir", type=Path, default=None)
    parser.add_argument("--handoff", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--world-id", default="world_261026")
    parser.add_argument("--spec", type=Path, default=None)
    parser.add_argument("--run-engines", action="store_true")
    parser.add_argument("--mujoco-backend", default="auto", choices=("auto", "mujoco", "stub"))
    parser.add_argument("--s3-physics-scene", action="store_true")
    parser.add_argument("--mujoco-xml", type=Path, default=None)
    parser.add_argument("--isaac-receipt", type=Path, default=None)
    parser.add_argument("--factory-receipts", type=Path, default=None)
    parser.add_argument("--factory-rtf", type=float, default=None)
    parser.add_argument("--real-snapshot", type=Path, default=None)
    parser.add_argument("--require-verified", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        if args.handoff is not None:
            if args.out_dir is None:
                raise ValueError("--handoff requires --out-dir")
            summary = run_m2_pipeline(
                args.handoff, args.out_dir, world_id=args.world_id, run_engines=args.run_engines,
                mujoco_backend=args.mujoco_backend, s3_physics_scene=args.s3_physics_scene,
                mujoco_xml=args.mujoco_xml, isaac_receipt=args.isaac_receipt,
                factory_receipts=args.factory_receipts, factory_rtf=args.factory_rtf,
                real_snapshot=args.real_snapshot, require_verified=args.require_verified,
            )
            print(json.dumps({k: summary[k] for k in (
                "spec_verdict", "static_audit_verdict", "runtime_audit_verdict",
                "coupled_verdict", "roundtrip_verdict", "real_accepted", "world_spec_sha256",
            )}, ensure_ascii=False))
            bad = (summary["static_audit_verdict"] == "failed"
                   or summary["runtime_audit_verdict"] == "failed"
                   or summary["roundtrip_verdict"] == "rejected")
            return 1 if bad else 0

        if args.export_dir is None:
            raise ValueError("either --export-dir or --handoff is required")
        spec = _read_json(args.spec) if args.spec else None
        report = audit_export_bundle(
            args.export_dir.resolve(),
            spec=spec,
            run_engines=args.run_engines,
            mujoco_xml=args.mujoco_xml,
            isaac_receipt=args.isaac_receipt,
        )
    except (OSError, ValueError) as exc:
        print(json.dumps({"schema": LOAD_AUDIT_SCHEMA, "static_verdict": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1

    if args.out is not None:
        _write_json(args.out, report)
    print(json.dumps({
        "static_verdict": report["static_verdict"],
        "runtime_verdict": report["runtime_verdict"],
        "claim_scope": report["claim_scope"],
        "world_spec_sha256": report["world_spec_sha256"],
    }, ensure_ascii=False))
    return 1 if report["static_verdict"] == "failed" or report["runtime_verdict"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
