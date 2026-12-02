"""Cross-stack speed parameter registry and continuous tuning pipeline tests."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "contracts/foundation") not in sys.path:
    sys.path.insert(0, str(REPO / "contracts/foundation"))
if str(REPO / "tools") not in sys.path:
    sys.path.insert(0, str(REPO / "tools"))

from core_common import speed_registry as reg  # noqa: E402
import speed_tuning_pipeline as pipe  # noqa: E402


def _candidate(overrides: dict) -> dict:
    return {"schema": reg.SCHEMA_CANDIDATE, "overrides": overrides}


def test_live_repo_speed_registry_audit_passes():
    res = reg.audit_repo(REPO)
    assert res["ok"] is True
    assert res["violations"] == []
    assert res["count"] == len(reg.CATALOG)


def test_validate_candidate_rejects_invariants_missing_evidence_and_cross_layer_breaks():
    # 1. Hard invariants cannot be overridden.
    for inv in ("fleet.lane_progress.MIN_GAP_M", "omx.chunk_library.GUARD_UNITS_PER_S", "omx.guarded_device.TRACK_DEG_S"):
        with pytest.raises(ValueError, match="invariant"):
            reg.validate_candidate(REPO, _candidate({inv: {"value": 1.0, "source": "tuned", "evidence": "test"}}))

    # 2. Missing provenance or unknown source is rejected.
    with pytest.raises(ValueError, match="evidence"):
        reg.validate_candidate(REPO, _candidate({
            "fleet.speed_table.DECEL_MPS2": {"value": 0.45, "source": "tuned", "evidence": "   "},
        }))
    with pytest.raises(ValueError, match="source"):
        reg.validate_candidate(REPO, _candidate({
            "fleet.speed_table.DECEL_MPS2": {"value": 0.45, "source": "guess", "evidence": "2026-12-01"},
        }))

    # 3. Cross-layer break: nav2 desired_linear_vel > core navigation.max_linear_velocity.
    with pytest.raises(ValueError, match="cross-layer invariant"):
        reg.validate_candidate(REPO, _candidate({
            "nav2.FollowPath.desired_linear_vel": {"value": 0.25, "source": "tuned", "evidence": "2026-12-01 sim"},
        }))


def test_bench_and_gate_pass_valid_candidate_and_reject_regression(tmp_path):
    good = _candidate({
        "fleet.speed_table.DECEL_MPS2": {"value": 0.50, "source": "measured", "evidence": "2026-12-01 stop test"},
        "fleet.speed_table.ACCEL_MPS2": {"value": 0.50, "source": "measured", "evidence": "2026-12-01 accel test"},
        "omx.cell_params.runner.pace_lag": {"value": 1.8, "source": "tuned", "evidence": "2026-12-01 bench"},
    })
    report = pipe.run_gate(REPO, good)
    assert report["verdict"] == "PASS"
    assert report["regressions"] == []
    assert report["metrics"]["fleet_single_lap_s"]["delta"] < 0.0
    assert report["metrics"]["omx_vel_within_guard"]["candidate"] == 1.0
    assert set(report["required_verify_tiers"]) == {"host_unit", "real_bench"}

    cand_file = tmp_path / "good.json"
    cand_file.write_text(json.dumps(good), encoding="utf-8")
    out_dir = tmp_path / "gate_out"
    assert pipe.main(["gate", "--repo", str(REPO), "--candidate", str(cand_file), "--out-dir", str(out_dir)]) == 0
    assert (out_dir / "report.json").exists()
    assert "VERDICT: PASS" in (out_dir / "report.md").read_text(encoding="utf-8")

    slow = copy.deepcopy(good)
    slow["overrides"] = {
        "fleet.speed_table.DECEL_MPS2": {"value": 0.12, "source": "tuned", "evidence": "2026-12-01 slow test"},
        "core.safety.fleet_linear": {"value": 0.06, "source": "tuned", "evidence": "2026-12-01 slow test"},
    }
    bad_report = pipe.run_gate(REPO, slow)
    assert bad_report["verdict"] == "REJECT"
    assert any("regressed" in msg for msg in bad_report["regressions"])


def test_export_and_rollback_round_trip(tmp_path):
    sys.path.insert(0, str(REPO / "deploy/robot/omx"))
    try:
        import cell_params as prm
    finally:
        sys.path.remove(str(REPO / "deploy/robot/omx"))

    cand = _candidate({
        "core.safety.fleet_linear": {"value": 0.18, "source": "sim", "evidence": "2026-12-01 gazebo"},
        "core.safety.manual_linear": {"value": 0.14, "source": "measured", "evidence": "2026-12-01 track"},
        "omx.cell_params.runner.pace_lag": {"value": 1.8, "source": "tuned", "evidence": "2026-12-01 cell"},
    })
    cand_path = tmp_path / "cand.json"
    cand_path.write_text(json.dumps(cand), encoding="utf-8")

    core_out = tmp_path / "core_speed.json"
    assert pipe.main(["export", "--repo", str(REPO), "--candidate", str(cand_path),
                      "--target", "core-api", "--out", str(core_out)]) == 0
    assert json.loads(core_out.read_text(encoding="utf-8")) == {"fleet_linear": 0.18, "manual_linear": 0.14}

    omx_out = tmp_path / "cell-params.json"
    orig_doc = {"schema": prm.SCHEMA, "params": {
        "runner.pace_lag": {"value": 1.6, "unit": "joint_unit", "source": "default", "evidence": "baseline"},
    }}
    omx_out.write_text(json.dumps(orig_doc), encoding="utf-8")
    backup = tmp_path / "cell-params.bak.json"
    assert pipe.main(["export", "--repo", str(REPO), "--candidate", str(cand_path),
                      "--target", "omx-params", "--out", str(omx_out), "--backup", str(backup)]) == 0
    exported_vals = prm.validate(json.loads(omx_out.read_text(encoding="utf-8")))
    assert exported_vals["runner.pace_lag"] == 1.8
    assert Path(f"{omx_out}.history.jsonl").exists()

    assert pipe.main(["rollback", "--backup", str(backup), "--target", str(omx_out)]) == 0
    assert json.loads(omx_out.read_text(encoding="utf-8")) == orig_doc
