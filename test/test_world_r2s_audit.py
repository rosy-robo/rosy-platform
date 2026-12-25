"""Tests for three-engine ROSY World static/runtime load audit (D-1094 M2-prep)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
SIM_DIR = ROOT / "tools" / "sim"
for _p in (str(TEST_DIR), str(SIM_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_world_r2s_roundtrip as fixture  # noqa: E402
import world_r2s_audit as audit  # noqa: E402
import world_r2s_pipeline as pipe  # noqa: E402


def _export(tmp_path: Path) -> tuple[dict, Path]:
    handoff = fixture._handoff(tmp_path / "handoff")
    spec = pipe.create_world_spec(world_id="world_261026", handoff_dir=handoff)
    verif = pipe.verify_world_spec(spec)
    out = tmp_path / "export"
    pipe.export_sim_bundle(spec, verif, out, handoff_dir=handoff)
    return spec, out


def test_load_audit_static_pass_and_pending_lab_runtime(tmp_path: Path) -> None:
    spec, out = _export(tmp_path)
    report = audit.audit_export_bundle(out, spec=spec)
    assert report["schema"] == audit.LOAD_AUDIT_SCHEMA
    assert report["static_verdict"] == "passed"
    assert report["runtime_verdict"] == "pending_lab_hosts"
    assert report["claim_scope"] == "static_export_audit_only"
    assert report["manifest_check"]["ok"] is True
    assert all(report["engines"][k]["static_ok"] is True for k in ("gazebo", "isaac", "mujoco"))
    assert all(report["engines"][k]["runtime_status"] == "skipped_unavailable" for k in ("gazebo", "isaac", "mujoco"))


def test_load_audit_detects_tampered_manifest_and_usda_units(tmp_path: Path) -> None:
    spec, out = _export(tmp_path)
    usda = out / "isaac" / "scene" / "world_261026.usda"
    usda.write_text("#usda 1.0\n(metersPerUnit = 0.01)\n", encoding="utf-8")
    tampered = audit.audit_export_bundle(out, spec=spec)
    assert tampered["static_verdict"] == "failed"
    assert any("world_261026.usda" in r for r in tampered["manifest_check"]["reasons"])
    assert tampered["engines"]["isaac"]["static_ok"] is False


def test_load_audit_runtime_modes_and_cli_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec, out = _export(tmp_path)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec) + "\n", encoding="utf-8")
    xml_path = tmp_path / "scene.xml"
    xml_path.write_text("<mujoco/>", encoding="utf-8")

    # exit 3 from world_physics_smoke -> skipped_unavailable (runtime pending, CLI exit 0)
    monkeypatch.setattr(audit.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(
        audit.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=[], returncode=3, stdout='{"ok": false}', stderr=""),
    )
    out_json = tmp_path / "audit.json"
    assert audit.main(["--export-dir", str(out), "--spec", str(spec_path), "--run-engines",
                       "--mujoco-xml", str(xml_path), "--out", str(out_json)]) == 0
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert saved["runtime_verdict"] == "pending_lab_hosts"
    assert saved["engines"]["mujoco"]["runtime_status"] == "skipped_unavailable"

    # exit 4 from world_physics_smoke -> failed (CLI exit 1)
    monkeypatch.setattr(
        audit.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=[], returncode=4, stdout='{"ok": false}', stderr="load err"),
    )
    assert audit.main(["--export-dir", str(out), "--run-engines", "--mujoco-xml", str(xml_path)]) == 1

    # Full 3-engine pass when gz + mujoco smoke + valid isaac receipt all pass
    isaac_rec = tmp_path / "isaac-receipt.json"
    isaac_rec.write_text(json.dumps({"passed": True, "world_spec_sha256": spec["world_spec_sha256"]}), encoding="utf-8")
    monkeypatch.setattr(audit.shutil, "which", lambda _cmd: "/usr/bin/gz")
    monkeypatch.setattr(
        audit.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=[], returncode=0, stdout='{"ok": true}', stderr=""),
    )
    full = audit.audit_export_bundle(out, spec=spec, run_engines=True, mujoco_xml=xml_path, isaac_receipt=isaac_rec)
    assert full["static_verdict"] == "passed"
    assert full["runtime_verdict"] == "passed"
    assert full["claim_scope"] == "three_engine_load_audit_not_device"


def test_run_m2_pipeline_end_to_end_stub_and_bundle(tmp_path: Path) -> None:
    handoff = fixture._handoff(tmp_path / "handoff")
    m2_out = tmp_path / "m2-out"
    assert audit.main(["--handoff", str(handoff), "--out-dir", str(m2_out), "--mujoco-backend", "stub"]) == 0

    summary = json.loads((m2_out / "m2-summary.json").read_text(encoding="utf-8"))
    assert summary["schema"] == audit.M2_SUMMARY_SCHEMA
    assert summary["static_audit_verdict"] == "passed"
    assert summary["runtime_audit_verdict"] == "pending_lab_hosts"
    assert summary["coupled_verdict"] == "contract_pass_physics_pending"
    assert summary["roundtrip_verdict"] == "contract_pass_physics_pending"
    assert summary["real_accepted"] is False

    report = json.loads((m2_out / "r2s-s2r-report.json").read_text(encoding="utf-8"))
    assert report["runs"][0]["s3_stop"]["in_bounds"] is True
    assert report["stage_matrix"]["s3_stop"]["coupled"] == "pass"

    bundle = m2_out / "bundle"
    assert (bundle / "data" / "load-audit.json").is_file()
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["r2s_s2r"]["load_audit"]["bundle_path"] == "data/load-audit.json"
    sums = (bundle / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert manifest["r2s_s2r"]["load_audit"]["sha256"] in sums
