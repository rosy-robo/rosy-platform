"""Honest Sim-to-Real roundtrip comparison for Rosy World (D-1094, D-480, D-947, D-1012, D-1088).

    python tools/sim/world_sim_roundtrip.py compare --spec spec.json --evidence runs.json --out report.json
    python tools/sim/world_sim_roundtrip.py verify --spec spec.json --evidence runs.json \\
        --attach-bundle bundle --update-sums

Simulation never accepts real hardware; stub and low-RTF runs stay inconclusive.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

HERE = Path(__file__).resolve().parent
for _rel in (".", "../../operations/fleet", "../../contracts/foundation"):
    _p = str((HERE / _rel).resolve())
    if _p not in sys.path:
        sys.path.insert(0, _p)
import world_env_adapter as env_adapter  # noqa: E402
from world_r2s_pipeline import (  # noqa: E402
    G1_STAGES,
    canonical_physics_sha256,
    canonical_spec_sha256,
    verify_world_spec,
)

ROUNDTRIP_SCHEMA = "rosy.world.roundtrip-report.v1"
MIN_VALID_RTF = 0.9
VALID_BACKENDS = ("gazebo", "mujoco", "isaac", "coupled")
STUB_MARKERS = (("evidence_kind", "contract_stub"), ("stream_mode", "synthetic_demo"), ("mujoco_backend", "stub"))


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {token}")


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=_reject_constant)


def _finite(value: Any, default: float) -> float:
    out = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default
    return out if math.isfinite(out) else default


def _stop_residual(evidence: dict, limits: dict) -> dict:
    """S3 stop error in mm / degrees against the zone-centre limits."""
    stop = evidence.get("s3_stop") if isinstance(evidence.get("s3_stop"), dict) else {}
    pose, ref = stop.get("pose_m"), limits.get("reference_pose", [0, 0, 0])
    if not isinstance(pose, (list, tuple)) or len(pose) < 3:
        return {"dx_mm": None, "dy_mm": None, "dyaw_deg": None, "in_bounds": False}
    dx = (_finite(pose[0], float("nan")) - float(ref[0])) * 1000.0
    dy = (_finite(pose[1], float("nan")) - float(ref[1])) * 1000.0
    yaw = _finite(stop.get("yaw_rad", pose[2]), float("nan")) - float(ref[2])
    dyaw = math.degrees(math.atan2(math.sin(yaw), math.cos(yaw)))
    in_bounds = (abs(dx) <= float(limits["longitudinal_m"]) * 1000
                 and abs(dy) <= float(limits["lateral_m"]) * 1000
                 and abs(dyaw) <= math.degrees(float(limits["heading_rad"])))
    return {"dx_mm": round(dx, 3), "dy_mm": round(dy, 3), "dyaw_deg": round(dyaw, 4), "in_bounds": bool(in_bounds)}


def _contact_metrics(evidence: dict) -> dict:
    """Contact facts are geometry candidates, never PhysX or device acceptance (D-947)."""
    contact = evidence.get("contact") if isinstance(evidence.get("contact"), dict) else {}
    both = contact.get("held_by_both") is True
    lift, settled = _finite(contact.get("lift_mm"), 0.0), _finite(contact.get("settled_s"), 0.0)
    return {"held_by_both": both, "lift_mm": lift, "settled_s": settled,
            "ok": bool(both and lift >= 20.0 and settled >= 0.30)}


def _run_status(evidence: dict, spec: dict) -> tuple[bool, str, str]:
    """Return (accepted, reason, status) with fail-closed hash/parity/claim checks."""
    if evidence.get("backend") not in (*VALID_BACKENDS, "real"):
        return False, "invalid_backend", "rejected"
    expected_spec = spec.get("world_spec_sha256")
    expected_phys = spec.get("physics", {}).get("physics_sha256")
    if not expected_spec or evidence.get("world_spec_sha256") != expected_spec:
        return False, "hash_mismatch", "rejected"
    if not expected_phys or evidence.get("physics_sha256") != expected_phys:
        return False, "hash_mismatch", "rejected"
    parity = env_adapter.verify_parity(spec.get("parity"), evidence.get("parity"))
    if not parity["ok"]:
        return False, "parity_mismatch:" + ",".join(parity["reasons"]), "rejected"
    if evidence.get("contact_claim") == "physx_accepted" and evidence.get("backend") != "isaac":
        return False, "non_isaac_cannot_claim_physx", "rejected"
    if evidence.get("backend") == "mujoco" and (
            evidence.get("contact_claim") == "physx_accepted" or evidence.get("real_accepted") is True):
        return False, "mujoco_cannot_claim_physx_or_real", "rejected"
    if evidence.get("real_accepted") is True and evidence.get("adapter") != "real":
        return False, "simulation_cannot_accept_real", "rejected"
    if _finite(evidence.get("rtf"), 0.0) < MIN_VALID_RTF:
        return False, "rtf_below_threshold", "inconclusive"
    return True, "", "passed"


def _gap_entries(real_accepted: bool, physics_ok: bool, rtf_ok: bool) -> list[dict]:
    """D-480 tiers: M modelling, R real replay, D device runtime, infra host."""
    return [
        {"id": "G-R2S-M-contact", "tier": "M", "gap": "grip/friction contact model not proven on device",
         "state": "sim_only" if physics_ok else "open"},
        {"id": "G-R2S-R-route", "tier": "R", "gap": "C2-S1-S3 real-drive replay not attached",
         "state": "closed" if real_accepted else "open"},
        {"id": "G-R2S-D-admission", "tier": "D", "gap": "device admission and final cmd_vel authority are outside sim",
         "state": "open"},
        {"id": "G-R2S-INFRA-rtf", "tier": "infra", "gap": f"sim host RTF >= {MIN_VALID_RTF} not established",
         "state": "closed" if rtf_ok else "open"},
    ]


def compare_roundtrip(spec: dict, evidence_list: list[dict], *, real_evidence: dict | None = None,
                      verification: dict | None = None, export_manifest: dict | None = None) -> dict:
    """Compare backend evidence against one spec; refuse unsupported claims and keep scopes honest."""
    runs, rejected, stage_matrix = [], [], {stage: {} for stage in G1_STAGES}
    inconclusive, stub_seen, contact_ok = False, False, False
    claim = "none"
    limits = spec.get("cell", {}).get("s3_limits", {})
    spec_valid = True
    try:
        if (canonical_spec_sha256(spec) != spec.get("world_spec_sha256")
                or canonical_physics_sha256(spec.get("physics", {})) != spec.get("physics", {}).get("physics_sha256")
                or verify_world_spec(spec, require_g1_places=False, require_physical_assets=False)["verdict"] == "refused"):
            spec_valid = False
    except (TypeError, ValueError, KeyError):
        spec_valid = False
    if not spec_valid:
        rejected.append({"backend": None, "reason": "tampered_or_invalid_spec"})
    for evidence in evidence_list:
        if not isinstance(evidence, dict):
            rejected.append({"backend": None, "reason": "not_an_object"})
            continue
        backend = evidence.get("backend")
        accepted, reason, status = _run_status(evidence, spec)
        if not accepted and status == "rejected":
            rejected.append({"backend": backend, "reason": reason})
            continue
        if status == "inconclusive":
            inconclusive = True
        stub = any(evidence.get(key) == value for key, value in STUB_MARKERS)
        stages = evidence.get("stages") if isinstance(evidence.get("stages"), list) else []
        residual = _stop_residual(evidence, limits)
        contact = {"claim": "not_evaluated", **_contact_metrics(evidence)} if stub else {
            "claim": str(evidence.get("contact_claim") or "not_evaluated"), **_contact_metrics(evidence)}
        if stub:
            stub_seen, contact["claim"], contact["ok"] = True, "not_evaluated", False
        elif status == "passed" and contact["ok"]:
            contact_ok, claim = True, contact["claim"]
        elif claim == "none":
            claim = contact["claim"]
        for stage in G1_STAGES:
            if stage == "s3_stop" and ("s3_stop" in stages or isinstance(evidence.get("s3_stop"), dict)) and not residual["in_bounds"]:
                stage_matrix[stage][str(backend)] = "fail"
            else:
                stage_matrix[stage][str(backend)] = "pass" if stage in stages else "missing"
        runs.append({"backend": backend, "adapter": evidence.get("adapter", "sim"), "status": status,
                     "rtf": _finite(evidence.get("rtf"), 0.0), "stub": stub,
                     "reason": reason, "s3_stop": residual, "contact": contact,
                     "stages": [str(s) for s in stages]})
    real_accepted = False
    if isinstance(real_evidence, dict):
        real_stub = any(real_evidence.get(key) == value for key, value in STUB_MARKERS)
        if real_stub:
            rejected.append({"backend": "real", "reason": "real_evidence_cannot_be_stub"})
        else:
            real_ok, _, real_status = _run_status({**real_evidence, "backend": "real"}, spec)
            parity_ok = env_adapter.verify_parity(spec.get("parity"), real_evidence.get("parity"))["ok"]
            real_stages = real_evidence.get("stages") if isinstance(real_evidence.get("stages"), list) else []
            real_accepted = bool(real_ok and real_status == "passed" and real_evidence.get("adapter") == "real"
                                 and parity_ok and all(stage in real_stages for stage in G1_STAGES))
    verification_ok = verification is None or (verification.get("world_spec_sha256") == spec.get("world_spec_sha256")
                                               and verification.get("verdict") != "refused")
    bundle_ok = export_manifest is None or (export_manifest.get("world_spec_sha256") == spec.get("world_spec_sha256")
                                            and export_manifest.get("physics_sha256") == spec.get("physics", {}).get("physics_sha256"))
    if not verification_ok or not bundle_ok:
        rejected.append({"backend": None, "reason": "spec_binding_mismatch"})
    if stub_seen:
        claim = "not_evaluated"
    if rejected:
        verdict = "rejected"
    elif stub_seen:
        verdict = "contract_pass_physics_pending"
    elif inconclusive:
        verdict = "inconclusive"
    elif contact_ok and all(all(value == "pass" for value in row.values()) for row in stage_matrix.values()):
        verdict = "simulation_passed"
    else:
        verdict = "simulation_pending"
    return {
        "schema": ROUNDTRIP_SCHEMA, "generated_utc": datetime.now(timezone.utc).isoformat(),
        "world_spec_sha256": spec.get("world_spec_sha256"),
        "physics_sha256": spec.get("physics", {}).get("physics_sha256"),
        "overall_verdict": verdict, "inconclusive": inconclusive, "contact_claim": claim,
        "real_accepted": real_accepted, "claim_scope": "local_sim_contract_not_device_or_field",
        "runs": runs, "rejected": rejected, "stage_matrix": stage_matrix,
        "gaps": _gap_entries(real_accepted, contact_ok, not inconclusive),
        "verification_binding": {"ok": verification_ok}, "bundle_binding": {"ok": bundle_ok},
    }


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _verify_bundle(bundle: Path) -> None:
    """Refuse to attach a report to a bundle whose SHA256SUMS.txt no longer matches."""
    sums = bundle / "SHA256SUMS.txt"
    if not sums.is_file():
        raise ValueError(f"{sums}: missing SHA256SUMS.txt")
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, sep, rel = line.strip().partition("  ")
        if not sep or not (bundle / rel).is_file():
            raise ValueError(f"{rel}: missing bundle file")
        if hashlib.sha256((bundle / rel).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{rel}: SHA-256 mismatch")


def _update_sums(bundle: Path) -> None:
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(bundle).as_posix()}"
             for p in sorted(bundle.rglob("*")) if p.is_file() and p.name != "SHA256SUMS.txt" and "__pycache__" not in p.parts]
    _atomic_write(bundle / "SHA256SUMS.txt", ("\n".join(lines) + "\n").encode("utf-8"))


def _load_evidence(path: Path) -> list[dict]:
    value = _read_json(path)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return value
    raise ValueError(f"{path}: expected a JSON object or list of objects")


def _extract_pose_m(doc: Any) -> list[float] | None:
    if not isinstance(doc, dict):
        return None
    pose = doc.get("pose_m")
    if isinstance(pose, (list, tuple)) and len(pose) >= 3:
        vals = [pose[0], pose[1], doc.get("yaw_rad", pose[2])]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in vals):
            return [float(vals[0]), float(vals[1]), float(vals[2])]
    inner = doc.get("pose") if isinstance(doc.get("pose"), dict) else doc
    x, y = inner.get("x_m", inner.get("x")), inner.get("y_m", inner.get("y"))
    yaw = inner.get("yaw_rad", inner.get("yaw"))
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in (x, y, yaw)):
        return [float(x), float(y), float(yaw)]
    return None


def evidence_from_factory_receipts(
    receipts_path: Path,
    spec: dict,
    *,
    rtf: float | None = None,
    contact: dict | None = None,
    contact_claim: str = "not_evaluated",
) -> dict:
    """Adapt a verified 7-stage factory receipt bundle into a roundtrip evidence entry."""
    import factory_flow_receipts  # noqa: PLC0415

    resolved = receipts_path.resolve()
    errors, summary = factory_flow_receipts.verify(resolved)
    if errors:
        raise ValueError("invalid factory receipts: " + "; ".join(errors))
    rows = _read_json(resolved)
    if not isinstance(rows, list):
        raise ValueError(f"{resolved}: expected receipt list")

    parity = dict(spec.get("parity") or {})
    parity["site_map_sha256"] = summary["bindings"]["site_map_sha256"]
    stages = [str(row["stage"]) for row in rows if row.get("status") == "pass"]
    s3_stop = None
    for row in rows:
        if row.get("stage") != "s3_stop":
            continue
        ev_items = row.get("evidence") or []
        if ev_items and isinstance(ev_items[0], dict) and ev_items[0].get("path"):
            ev_path = (resolved.parent / str(ev_items[0]["path"])).resolve()
            if ev_path.suffix.lower() == ".json" and ev_path.is_file():
                try:
                    pose = _extract_pose_m(_read_json(ev_path))
                except (OSError, ValueError):
                    pose = None
                if pose is not None:
                    s3_stop = {"pose_m": pose, "yaw_rad": pose[2]}
        break

    out: dict[str, Any] = {
        "backend": "coupled",
        "adapter": "gazebo",
        "world_spec_sha256": spec.get("world_spec_sha256"),
        "physics_sha256": spec.get("physics", {}).get("physics_sha256"),
        "parity": parity,
        "rtf": _finite(rtf, 0.0) if rtf is not None else 0.0,
        "stages": stages,
        "contact_claim": contact_claim,
    }
    if s3_stop is not None:
        out["s3_stop"] = s3_stop
    if isinstance(contact, dict):
        out["contact"] = dict(contact)
    return out


def evidence_from_real_site_snapshot(
    snapshot_path: Path,
    spec: dict,
    *,
    stages: list[str] | None = None,
) -> dict:
    """Adapt a ``rosy.world.factory-state.v1`` real-site snapshot for honest comparison."""
    doc = _read_json(snapshot_path)
    if not isinstance(doc, dict) or doc.get("adapter") != "real":
        raise ValueError(f"{snapshot_path}: expected real-site snapshot with adapter == 'real'")
    parity = doc.get("parity")
    if not isinstance(parity, dict):
        raise ValueError(f"{snapshot_path}: missing parity dict")
    pinky = doc.get("pinky") if isinstance(doc.get("pinky"), dict) else {}
    pose = _extract_pose_m(pinky)
    out: dict[str, Any] = {
        "backend": "real",
        "adapter": "real",
        "world_spec_sha256": spec.get("world_spec_sha256"),
        "physics_sha256": spec.get("physics", {}).get("physics_sha256"),
        "parity": parity,
        "rtf": 1.0,
        "stages": list(stages or []),
        "contact_claim": "not_evaluated",
    }
    if pose is not None:
        out["s3_stop"] = {"pose_m": pose, "yaw_rad": pose[2]}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "verify"):
        cmd = sub.add_parser(name)
        for flag in ("spec", "evidence", "real-evidence", "factory-receipts", "real-snapshot",
                     "verification", "export-manifest", "out", "attach-bundle"):
            cmd.add_argument(f"--{flag}", type=Path)
        cmd.add_argument("--factory-rtf", type=float, default=None)
        if name == "verify":
            cmd.add_argument("--update-sums", action="store_true")
    args = parser.parse_args(argv)
    try:
        spec = _read_json(args.spec) if args.spec else None
        if not isinstance(spec, dict):
            raise ValueError("--spec must name a JSON object")
        evidences: list[dict] = _load_evidence(args.evidence) if args.evidence else []
        if args.factory_receipts:
            evidences.append(evidence_from_factory_receipts(args.factory_receipts, spec, rtf=args.factory_rtf))
        if not evidences:
            raise ValueError("compare/verify requires --evidence and/or --factory-receipts")
        real = _read_json(args.real_evidence) if args.real_evidence else None
        if isinstance(real, list):
            real = real[0] if real else None
        if real is None and args.real_snapshot:
            real = evidence_from_real_site_snapshot(args.real_snapshot, spec)
        report = compare_roundtrip(spec, evidences, real_evidence=real,
                                   verification=_read_json(args.verification) if args.verification else None,
                                   export_manifest=_read_json(args.export_manifest) if args.export_manifest else None)
        out = args.out
        if args.cmd == "verify":
            if args.attach_bundle is None:
                raise ValueError("verify requires --attach-bundle")
            bundle = args.attach_bundle.resolve()
            _verify_bundle(bundle)
            out = out or bundle / "data" / "r2s-s2r-report.json"
            if args.update_sums:
                report_bytes = (json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
                _atomic_write(out, report_bytes)
                manifest_path = bundle / "manifest.json"
                if manifest_path.is_file() and out == bundle / "data" / "r2s-s2r-report.json":
                    manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(manifest_doc, dict):
                        manifest_doc.setdefault("r2s_s2r", {})["roundtrip_report"] = {
                            "bundle_path": "data/r2s-s2r-report.json",
                            "sha256": hashlib.sha256(report_bytes).hexdigest(),
                        }
                        _atomic_write(manifest_path, (json.dumps(manifest_doc, indent=2) + "\n").encode("utf-8"))
                _update_sums(bundle)
        if out and not (args.cmd == "verify" and args.update_sums):
            _atomic_write(out, (json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode())
        print(json.dumps({"cmd": args.cmd, "overall_verdict": report["overall_verdict"],
                          "inconclusive": report["inconclusive"], "contact_claim": report["contact_claim"],
                          "real_accepted": report["real_accepted"], "rejected": len(report["rejected"])},
                         ensure_ascii=False))
        return 1 if report["overall_verdict"] == "rejected" else 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"cmd": args.cmd, "overall_verdict": "rejected", "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
