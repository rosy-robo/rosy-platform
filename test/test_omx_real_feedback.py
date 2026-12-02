"""Tests for OMX real-attempt feedback ingest, DR widening, and fail-closed promotion gating."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/sim"))
import omx_real_feedback as fb  # noqa: E402


def test_false_green_blocks_promotion_and_flags_investigation():
    attempts = [
        {"outcome": "ok", "generic_rigid": True},
        {"outcome": "pass", "sim_preflight": {"ok": True}},
        {"outcome": "fail", "sim_preflight": {"ok": True}, "fail_class": "miss"},
    ]
    summary = fb.ingest_real_outcomes(attempts)
    assert summary["total"] == 3
    assert summary["ok"] == 2
    assert summary["fail"] == 1
    assert summary["false_green_count"] == 1
    assert summary["generic_rigid_count"] == 1

    proposal = fb.propose_sim_updates(summary)
    assert proposal["schema"] == fb.SCHEMA
    assert proposal["promote_allowed"] is False
    assert "investigate_false_green" in proposal["next_actions"]


def test_empirical_errors_and_twin_gaps_widen_dr_within_bounds():
    attempts = [
        {"outcome": "ok", "wrist_align": {"dx_mm": 3.0, "dy_mm": 4.0}, "z_error_mm": 2.0, "yaw_error_deg": 4.0},
        {"outcome": "failed", "xy_error_mm": 8.0, "z_error_mm": 4.0, "yaw_error_deg": 6.0, "fail_class": "shallow_z"},
        {"outcome": "refused", "xy_error_mm": 50.0, "z_error_mm": 30.0, "yaw_error_deg": 40.0, "fail_class": "slip_or_drop"},
    ]
    twins = [
        {
            "episode": "ep1",
            "tracking": {
                "real_lag_s": [0.18, 0.24, 0.20, 0.15, 0.12],
                "fitted": {"rms_deg": [0.8, 1.0, 1.2, 0.9, 1.1]},
            },
            "view": {"top": {"median_px": 14.5, "within": False}},
        }
    ]
    summary = fb.ingest_real_outcomes(attempts, twin_reports=twins)
    assert summary["camera_gaps"] == {"top": {"max_median_px": 14.5, "any_outside": True}}
    assert summary["max_real_lag_s"] == 0.24
    assert summary["mean_joint_rms_deg"] == 1.0

    proposal = fb.propose_sim_updates(summary)
    dr = proposal["dr_next"]
    assert dr["xy_jitter_mm"] == fb.MAX_XY_MM
    assert dr["z_jitter_mm"] == fb.MAX_Z_MM
    assert dr["yaw_jitter_deg"] == fb.MAX_YAW_DEG
    assert dr["servo_lag_s"] == 0.24
    assert dr["zero_error_deg"] == 1.0
    assert dr["friction_scale_range"][0] == round(fb.DEFAULT_DR["friction_scale_range"][0] - 0.15, 4)
    assert dr["friction_scale_range"][0] >= fb.FRICTION_BOUNDS[0]
    assert proposal["camera_recal_required"] is True
    assert proposal["promote_allowed"] is False
    assert proposal["next_actions"][0] == "recalibrate_camera"
    assert "widen_sim_dr" in proposal["next_actions"]


def test_evaluate_promotion_gate_fail_closed_cases():
    base = {"success_rate": 0.7, "mean_rms_deg": 0.6}

    clean = fb.evaluate_promotion_gate(
        base,
        {"episodes": 4, "false_green_count": 0, "success_rate": 0.85, "mean_rms_deg": 0.75, "camera_drift_ok": True},
    )
    assert clean["promote"] is True
    assert clean["reason"] == "ok"

    cases = [
        ("no_false_green", {"episodes": 4, "false_green_count": 1, "success_rate": 0.9, "mean_rms_deg": 0.5}),
        ("min_episodes", {"episodes": 2, "false_green_count": 0, "success_rate": 0.9, "mean_rms_deg": 0.5}),
        ("success_rate", {"episodes": 4, "false_green_count": 0, "success_rate": 0.65, "mean_rms_deg": 0.5}),
        ("rms_regression", {"episodes": 4, "false_green_count": 0, "success_rate": 0.9, "mean_rms_deg": 0.9}),
        ("rms_regression", {"episodes": 4, "false_green_count": 0, "success_rate": 0.9}),
        ("camera_drift_ok", {"episodes": 4, "false_green_count": 0, "success_rate": 0.9, "mean_rms_deg": 0.5, "camera_drift_ok": False}),
    ]
    for expected_failed_check, cand in cases:
        res = fb.evaluate_promotion_gate(base, cand)
        assert res["promote"] is False
        assert res["checks"][expected_failed_check] is False


def test_run_feedback_cycle_writes_outputs(tmp_path):
    attempts_path = tmp_path / "attempts.jsonl"
    rows = [
        {"outcome": "ok", "xy_error_mm": 3.2, "z_error_mm": 1.6, "yaw_error_deg": 3.0},
        {"outcome": True, "xy_error_mm": 4.0, "z_error_mm": 2.0, "yaw_error_deg": 4.0},
        {"outcome": "pass", "xy_error_mm": 3.6, "z_error_mm": 1.8, "yaw_error_deg": 3.5},
    ]
    attempts_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    twin_dir = tmp_path / "twins" / "ep1"
    twin_dir.mkdir(parents=True)
    (twin_dir / "twin.json").write_text(
        json.dumps(
            {
                "episode": "ep1",
                "tracking": {"real_lag_s": [0.12] * 5, "best": {"rms_deg": [0.6] * 5}},
                "view": {"wrist": {"median_px": 2.5, "within": True}},
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "out"
    report = fb.run_feedback_cycle(attempts_path, twin_dirs=[tmp_path / "twins"], out_dir=out_dir)
    assert report["promote_allowed"] is True
    assert "ready_for_policy_mix" in report["next_actions"]

    written_report = json.loads((out_dir / "feedback_report.json").read_text(encoding="utf-8"))
    written_dr = json.loads((out_dir / "dr_next.json").read_text(encoding="utf-8"))
    assert written_report == report
    assert written_dr == report["dr_next"]
    assert written_dr["xy_jitter_mm"] > fb.DEFAULT_DR["xy_jitter_mm"]
