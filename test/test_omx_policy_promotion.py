"""Tests for fail-closed OMX ACT policy promotion ladder (L1 sim -> L2 shadow -> L3 real)."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/sim"))
import omx_policy_promotion as pp  # noqa: E402


def _good_round():
    return {"status": "passed", "eval": {"n": 10, "passed": 9}, "eval_ik": {"n": 10, "passed": 8}}


def _shadow_row(delta=2.0, *, sha="abc123", camera_sources=None, error=None, missing=None, schema=pp.SHADOW_SCHEMA):
    obs = {"positions": [0.0, 0.0, 0.0, 0.0, 0.0, 10.0]}
    if sha is not None:
        obs["top_frame_sha256"] = sha
    if camera_sources is not None:
        obs["camera_sources"] = camera_sources
    row = {
        "schema": schema,
        "observation": obs,
        "proposed": [[delta, 0.0, 0.0, 0.0, 0.0, 10.0]],
    }
    if error is not None:
        row["error"] = error
    if missing is not None:
        row["missing"] = missing
    return row


def _good_shadow_rows(n=5):
    return [_shadow_row(delta=float(i + 1)) for i in range(n)]


def _good_verdicts(n=3):
    return [{"verified": True, "folded": True} for _ in range(n)]


def test_l1_pass_proposes_l2_shadow():
    res = pp.evaluate_promotion_pipeline(round_record=_good_round(), mix_manifest={"ok": True})
    assert res["schema"] == pp.SCHEMA
    assert res["authority"] == "proposal_only"
    assert res["allow_direct_actuation"] is False
    assert res["recommended_tier"] == "L2_shadow"
    assert res["reflux_ready"] is False
    assert res["stages"]["L1_sim"]["passed"] is True
    assert res["blocking_reasons"] == []


def test_l1_fail_blocks_promotion():
    regressed = {"status": "passed", "eval": {"n": 10, "passed": 9}, "eval_ik": {"n": 10, "passed": 10}}
    res_reg = pp.evaluate_promotion_pipeline(round_record=regressed)
    assert res_reg["recommended_tier"] == "blocked"
    assert "L1_sim:beats_or_matches_ik" in res_reg["blocking_reasons"]

    fg_report = {"camera_recal_required": False, "promote_allowed": False, "summary": {"false_green_count": 1}}
    res_fg = pp.evaluate_promotion_pipeline(round_record=_good_round(), feedback_report=fg_report)
    assert res_fg["recommended_tier"] == "blocked"
    assert "L1_sim:feedback_clean" in res_fg["blocking_reasons"]

    res_mix = pp.evaluate_promotion_pipeline(round_record=_good_round(), mix_manifest={"ok": False})
    assert res_mix["recommended_tier"] == "blocked"
    assert res_mix["mix_ok"] is False
    assert "mix_manifest:not_ok" in res_mix["blocking_reasons"]

    bool_round = {"status": "passed", "eval": {"n": True, "passed": True}, "eval_ik": {"n": 10, "passed": 8}}
    assert pp.evaluate_l1_sim(bool_round)["passed"] is False
    assert pp.evaluate_l1_sim(None)["passed"] is False


def test_l2_shadow_pass_proposes_l3_limited_real():
    res = pp.evaluate_promotion_pipeline(
        round_record=_good_round(),
        shadow_rows=_good_shadow_rows(5),
        camera_drift_ok=True,
    )
    assert res["recommended_tier"] == "L3_limited_real_proposal"
    assert res["allow_direct_actuation"] is False
    assert res["reflux_ready"] is False
    assert res["stages"]["L2_shadow"]["passed"] is True
    assert res["stages"]["L2_shadow"]["max_delta"] == 5.0


def test_l2_shadow_fail_cases_block():
    cases = [
        ("error_rate_ok", _good_shadow_rows(4) + [_shadow_row(error="inputs_unavailable: wrist")], True),
        ("all_valid_proposals", _good_shadow_rows(4) + [_shadow_row(delta=float("nan"))], True),
        ("max_delta_ok", _good_shadow_rows(4) + [_shadow_row(delta=20.0)], True),
        ("all_valid_proposals", _good_shadow_rows(4) + [_shadow_row(sha=None)], True),
        ("camera_drift_ok", _good_shadow_rows(5), False),
    ]
    for expected_reason, rows, drift_ok in cases:
        res = pp.evaluate_promotion_pipeline(
            round_record=_good_round(),
            shadow_rows=rows,
            camera_drift_ok=drift_ok,
        )
        assert res["recommended_tier"] == "blocked"
        assert res["stages"]["L2_shadow"]["checks"][expected_reason] is False


def test_l3_pass_reaches_verified_and_reflux_ready():
    attempts = [{"outcome": "ok", "sim_preflight": {"ok": True}} for _ in range(3)]
    res = pp.evaluate_promotion_pipeline(
        round_record=_good_round(),
        shadow_rows=_good_shadow_rows(5),
        l3_verdicts=_good_verdicts(3),
        l3_attempts=attempts,
    )
    assert res["recommended_tier"] == "L3_verified"
    assert res["reflux_ready"] is True
    assert res["allow_direct_actuation"] is False
    assert res["stages"]["L3_limited_real"]["passed"] is True


def test_l3_fail_blocks_on_unfolded_or_false_green():
    unfolded = _good_verdicts(2) + [{"verified": True, "folded": False}]
    res_unfolded = pp.evaluate_promotion_pipeline(
        round_record=_good_round(),
        shadow_rows=_good_shadow_rows(5),
        l3_verdicts=unfolded,
    )
    assert res_unfolded["recommended_tier"] == "blocked"
    assert res_unfolded["reflux_ready"] is False
    assert "L3_limited_real:all_folded" in res_unfolded["blocking_reasons"]

    fg_attempts = [
        {"outcome": "ok", "sim_preflight": {"ok": True}},
        {"outcome": "fail", "sim_preflight": {"ok": True}, "fail_class": "miss"},
    ]
    res_fg = pp.evaluate_promotion_pipeline(
        round_record=_good_round(),
        shadow_rows=_good_shadow_rows(5),
        l3_verdicts=_good_verdicts(3),
        l3_attempts=fg_attempts,
    )
    assert res_fg["recommended_tier"] == "blocked"
    assert res_fg["reflux_ready"] is False
    assert "L3_limited_real:no_false_green" in res_fg["blocking_reasons"]


def test_cli_main_writes_receipt_and_respects_strict(tmp_path):
    round_path = tmp_path / "round.json"
    shadow_path = tmp_path / "act-shadow.jsonl"
    verdicts_path = tmp_path / "verdicts.json"
    out_dir = tmp_path / "out"

    round_path.write_text(json.dumps(_good_round()), encoding="utf-8")
    shadow_path.write_text("\n".join(json.dumps(r) for r in _good_shadow_rows(5)), encoding="utf-8")
    verdicts_path.write_text(json.dumps(_good_verdicts(3)), encoding="utf-8")

    rc_ok = pp.main(
        [
            "--round-json", str(round_path),
            "--shadow-jsonl", str(shadow_path),
            "--l3-verdicts", str(verdicts_path),
            "--out-dir", str(out_dir),
            "--strict",
        ]
    )
    assert rc_ok == 0
    receipt = json.loads((out_dir / "promotion_receipt.json").read_text(encoding="utf-8"))
    assert receipt["recommended_tier"] == "L3_verified"
    assert receipt["reflux_ready"] is True

    rc_blocked = pp.main(
        [
            "--round-json", str(round_path),
            "--shadow-jsonl", str(shadow_path),
            "--camera-drift-blocked",
            "--out-dir", str(out_dir),
            "--strict",
        ]
    )
    assert rc_blocked == 2
    blocked_receipt = json.loads((out_dir / "promotion_receipt.json").read_text(encoding="utf-8"))
    assert blocked_receipt["recommended_tier"] == "blocked"


def test_source_has_no_actuation_or_network_tokens():
    src = (Path(__file__).resolve().parents[1] / "tools/sim/omx_policy_promotion.py").read_text(encoding="utf-8")
    for token in ("torque", "requests", "socket", "act(", "send(", "mujoco", "torch"):
        assert token not in src, f"forbidden token found: {token}"


def test_l3_min_verified_checks_verified_count():
    verdicts = [{"verified": True, "folded": True}, {"verified": True, "folded": True}, {"verified": False, "folded": True}]
    res = pp.evaluate_l3_limited_real(verdicts, min_verified=3, min_verified_rate=0.5)
    assert res["passed"] is False
    assert res["checks"]["min_verified"] is False


def test_l1_feedback_malformed_summary_or_fg_fails_closed():
    bad_reports = [
        {"summary": None},
        {"summary": []},
        {"summary": "bad"},
        {"summary": {"false_green_count": False}},
        {"summary": {"false_green_count": 0.0}},
        {"summary": {"false_green_count": float("nan")}},
        {"summary": {"false_green_count": -1}},
    ]
    for rep in bad_reports:
        res = pp.evaluate_l1_sim(_good_round(), feedback_report=rep)
        assert res["passed"] is False
        assert res["checks"]["feedback_clean"] is False


def test_malformed_records_attempts_and_cli_fail_closed(tmp_path):
    for bad_json in ('"bad"', "123", "null"):
        bad_path = tmp_path / "bad_records.json"
        bad_path.write_text(bad_json, encoding="utf-8")
        try:
            pp._load_records(bad_path, "verdicts")
            raise AssertionError("expected ValueError")
        except ValueError:
            pass

    for bad_attempts in (["bad"], [{"outcome": "ok", "xy_error_mm": "bad"}]):
        l3 = pp.evaluate_l3_limited_real(_good_verdicts(3), bad_attempts)
        assert l3["passed"] is False
        assert l3["checks"]["no_false_green"] is False
        assert any(r.startswith("attempts_invalid") for r in l3["reasons"])

    broken_path = tmp_path / "broken.json"
    out_dir = tmp_path / "err_out"
    broken_path.write_text("{not valid json", encoding="utf-8")
    rc = pp.main(["--round-json", str(broken_path), "--out-dir", str(out_dir)])
    assert rc == 2
    err_receipt = json.loads((out_dir / "promotion_receipt.json").read_text(encoding="utf-8"))
    assert err_receipt["recommended_tier"] == "blocked"
    assert err_receipt["allow_direct_actuation"] is False
    assert err_receipt["blocking_reasons"][0].startswith("input_load_error:")


def test_pipeline_monotonicity_and_blocking_reasons_invariant():
    blocked_cases = [
        pp.evaluate_promotion_pipeline(round_record=_good_round(), camera_drift_ok=False),
        pp.evaluate_promotion_pipeline(round_record=_good_round(), l3_verdicts=_good_verdicts(3)),
        pp.evaluate_promotion_pipeline(round_record=_good_round(), l3_attempts=[{"outcome": "ok"}]),
        pp.evaluate_promotion_pipeline(
            round_record=_good_round(),
            shadow_rows=_good_shadow_rows(5),
            l3_attempts=[{"outcome": "fail", "sim_preflight": {"ok": True}}],
        ),
        pp.evaluate_promotion_pipeline(
            round_record=_good_round(),
            shadow_rows=_good_shadow_rows(5),
            l3_attempts=["bad"],
        ),
    ]
    for res in blocked_cases:
        assert res["recommended_tier"] == "blocked"
        assert res["reflux_ready"] is False
        assert len(res["blocking_reasons"]) > 0

    for ok_res in (
        pp.evaluate_promotion_pipeline(round_record=_good_round()),
        pp.evaluate_promotion_pipeline(round_record=_good_round(), shadow_rows=_good_shadow_rows(5)),
        pp.evaluate_promotion_pipeline(round_record=_good_round(), shadow_rows=_good_shadow_rows(5), l3_verdicts=_good_verdicts(3)),
    ):
        assert ok_res["recommended_tier"] != "blocked"
        assert ok_res["blocking_reasons"] == []
