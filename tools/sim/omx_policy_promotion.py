#!/usr/bin/env python3
"""Fail-closed OMX ACT policy promotion ladder: L1 sim -> L2 shadow -> L3 limited real."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

_SIM_DIR = str(Path(__file__).resolve().parent)
if _SIM_DIR not in sys.path:
    sys.path.insert(0, _SIM_DIR)
import omx_real_feedback  # noqa: E402

SCHEMA = "rosy.omx-policy-promotion.v1"
SHADOW_SCHEMA = "rosy.omx-act-shadow.v1"
DEFAULT_MIN_L1_N = 10
DEFAULT_MIN_L1_PASS_RATE = 0.90
DEFAULT_MIN_SHADOW_ROWS = 5
DEFAULT_MAX_FIRST_STEP_DELTA = 15.0
DEFAULT_MAX_P90_STEP_DELTA = 12.0
DEFAULT_MIN_L3_VERIFIED = 3
DEFAULT_MIN_L3_VERIFIED_RATE = 0.90

_is_num = omx_real_feedback._is_num
_p90 = omx_real_feedback._p90


def _load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_jsonl(path: Path) -> list[Any]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_records(path: Path, key: str) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        return []
    try:
        doc = json.loads(text)
    except ValueError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        if not all(isinstance(r, dict) for r in rows):
            raise ValueError("expected JSON objects in JSONL")
        return rows
    if isinstance(doc, dict):
        rows = list(doc[key]) if isinstance(doc.get(key), list) else [doc]
    elif isinstance(doc, list):
        rows = list(doc)
    else:
        raise ValueError("expected JSON list or object")
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError("expected JSON list or object")
    return rows


def evaluate_l1_sim(
    round_record: dict[str, Any] | None,
    *,
    min_eval_n: int = DEFAULT_MIN_L1_N,
    min_pass_rate: float = DEFAULT_MIN_L1_PASS_RATE,
    min_margin_over_ik: float = 0.0,
    feedback_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed L1 simulation gate against held-out eval, IK baseline, and real feedback."""
    rec = round_record if isinstance(round_record, dict) else {}
    ev = rec.get("eval") if isinstance(rec.get("eval"), dict) else {}
    ik = rec.get("eval_ik") if isinstance(rec.get("eval_ik"), dict) else {}
    ev_n, ev_passed = ev.get("n"), ev.get("passed")
    ik_n, ik_passed = ik.get("n"), ik.get("passed")

    ev_valid = _is_num(ev_n) and ev_n > 0 and _is_num(ev_passed) and 0 <= ev_passed <= ev_n
    ik_valid = _is_num(ik_n) and ik_n > 0 and _is_num(ik_passed) and 0 <= ik_passed <= ik_n
    pass_rate = (float(ev_passed) / float(ev_n)) if ev_valid else 0.0
    ik_pass_rate = (float(ik_passed) / float(ik_n)) if ik_valid else 0.0

    if feedback_report is None:
        feedback_clean = True
    elif isinstance(feedback_report, dict):
        summary = feedback_report.get("summary")
        if "summary" in feedback_report and not isinstance(summary, dict):
            feedback_clean = False
        else:
            fg = summary.get("false_green_count", 0) if isinstance(summary, dict) else 0
            feedback_clean = (
                feedback_report.get("camera_recal_required") is not True
                and isinstance(fg, int)
                and _is_num(fg)
                and fg == 0
                and feedback_report.get("promote_allowed") is not False
            )
    else:
        feedback_clean = False

    checks = {
        "round_status_passed": rec.get("status") == "passed",
        "min_eval_n": ev_valid and ev_n >= min_eval_n,
        "pass_rate_ok": ev_valid and pass_rate >= min_pass_rate,
        "beats_or_matches_ik": ik_valid and ev_valid and pass_rate >= ik_pass_rate + min_margin_over_ik,
        "feedback_clean": feedback_clean,
    }
    return {
        "tier": "L1_sim",
        "passed": all(checks.values()),
        "eval_n": int(ev_n) if (_is_num(ev_n) and ev_n >= 0) else 0,
        "pass_rate": pass_rate,
        "ik_n": int(ik_n) if (_is_num(ik_n) and ik_n >= 0) else 0,
        "ik_pass_rate": ik_pass_rate,
        "checks": checks,
        "reasons": [k for k, ok in checks.items() if not ok],
    }


def evaluate_l2_shadow(
    shadow_rows: list[dict[str, Any]] | None,
    *,
    min_rows: int = DEFAULT_MIN_SHADOW_ROWS,
    max_error_rate: float = 0.0,
    max_first_step_delta: float = DEFAULT_MAX_FIRST_STEP_DELTA,
    max_p90_step_delta: float = DEFAULT_MAX_P90_STEP_DELTA,
    camera_drift_ok: bool = True,
) -> dict[str, Any]:
    """Fail-closed L2 shadow gate verifying provenance, schema, finite proposals, and joint step bounds."""
    rows = shadow_rows if isinstance(shadow_rows, list) else []
    total_rows = len(rows)
    valid_rows = error_rows = invalid_rows = 0
    deltas: list[float] = []

    for row in rows:
        if not isinstance(row, dict) or row.get("schema", SHADOW_SCHEMA) != SHADOW_SCHEMA:
            invalid_rows += 1
            continue
        if row.get("error") or row.get("missing"):
            error_rows += 1
            continue
        obs = row.get("observation")
        positions = obs.get("positions") if isinstance(obs, dict) else None
        proposed = row.get("proposed")
        has_provenance = isinstance(obs, dict) and (bool(obs.get("top_frame_sha256")) or bool(obs.get("camera_sources")))
        valid_pos = isinstance(positions, list) and len(positions) >= 5 and all(_is_num(v) for v in positions)
        valid_prop = (
            isinstance(proposed, list)
            and len(proposed) > 0
            and isinstance(proposed[0], list)
            and len(proposed[0]) >= 5
            and all(_is_num(v) for v in proposed[0])
        )
        if has_provenance and valid_pos and valid_prop:
            deltas.append(max(abs(float(p) - float(s)) for p, s in zip(proposed[0][:5], positions[:5])))
            valid_rows += 1
        else:
            invalid_rows += 1

    max_delta = max(deltas) if deltas else None
    p90_delta = _p90(deltas)
    checks = {
        "camera_drift_ok": camera_drift_ok is True,
        "min_rows": total_rows > 0 and total_rows >= min_rows,
        "error_rate_ok": total_rows > 0 and (error_rows / total_rows) <= max_error_rate,
        "all_valid_proposals": total_rows > 0 and invalid_rows == 0 and valid_rows >= 1 and valid_rows >= (total_rows - error_rows),
        "max_delta_ok": max_delta is not None and max_delta <= max_first_step_delta,
        "p90_delta_ok": p90_delta is not None and p90_delta <= max_p90_step_delta,
    }
    return {
        "tier": "L2_shadow",
        "passed": all(checks.values()),
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "error_rows": error_rows,
        "invalid_rows": invalid_rows,
        "max_delta": max_delta,
        "p90_delta": p90_delta,
        "checks": checks,
        "reasons": [k for k, ok in checks.items() if not ok],
    }


def _write_receipt(receipt: dict[str, Any], out_dir: Path | None) -> None:
    if out_dir is not None:
        dest = Path(out_dir)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "promotion_receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")


def _check_attempts_false_green(attempts: Any) -> tuple[int, str | None]:
    if attempts is None:
        return 0, None
    if not isinstance(attempts, list) or not all(isinstance(a, dict) for a in attempts):
        return 0, "attempts_invalid: expected list of dicts"
    try:
        return int(omx_real_feedback.ingest_real_outcomes(attempts)["false_green_count"]), None
    except (TypeError, ValueError) as exc:
        return 0, f"attempts_invalid: {exc}"


def evaluate_l3_limited_real(
    verdicts: list[dict[str, Any]] | None,
    attempts: list[dict[str, Any]] | None = None,
    *,
    min_verified: int = DEFAULT_MIN_L3_VERIFIED,
    min_verified_rate: float = DEFAULT_MIN_L3_VERIFIED_RATE,
) -> dict[str, Any]:
    """Fail-closed L3 real-trial gate checking verified verdicts, fold confirmation, and zero False Greens."""
    rows = verdicts if isinstance(verdicts, list) else []
    total = len(rows)
    verified_count = sum(1 for v in rows if isinstance(v, dict) and v.get("verified") is True)
    all_folded = total > 0 and all(isinstance(v, dict) and v.get("folded") is True for v in rows)
    false_green_count, attempts_err = _check_attempts_false_green(attempts)
    verified_rate = (verified_count / total) if total > 0 else 0.0

    checks = {
        "min_verified": verified_count > 0 and verified_count >= min_verified,
        "all_folded": all_folded,
        "verified_rate_ok": total > 0 and verified_rate >= min_verified_rate,
        "no_false_green": attempts_err is None and false_green_count == 0,
    }
    reasons = [k for k, ok in checks.items() if not ok]
    if attempts_err is not None:
        reasons.append(attempts_err)
    return {
        "tier": "L3_limited_real",
        "passed": all(checks.values()),
        "total": total,
        "verified_count": verified_count,
        "verified_rate": verified_rate,
        "all_folded": all_folded,
        "false_green_count": false_green_count,
        "checks": checks,
        "reasons": reasons,
    }


def evaluate_promotion_pipeline(
    *,
    mix_manifest: dict[str, Any] | None = None,
    round_record: dict[str, Any] | None = None,
    shadow_rows: list[dict[str, Any]] | None = None,
    feedback_report: dict[str, Any] | None = None,
    l3_verdicts: list[dict[str, Any]] | None = None,
    l3_attempts: list[dict[str, Any]] | None = None,
    camera_drift_ok: bool = True,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Evaluate monotonic L1 -> L2 -> L3 policy promotion and optionally write promotion_receipt.json."""
    mix_ok = True if mix_manifest is None else (isinstance(mix_manifest, dict) and mix_manifest.get("ok") is True)
    drift_ok = camera_drift_ok is True
    l1 = evaluate_l1_sim(round_record, feedback_report=feedback_report)
    l2 = evaluate_l2_shadow(shadow_rows, camera_drift_ok=drift_ok) if shadow_rows is not None else None
    l3 = evaluate_l3_limited_real(l3_verdicts, l3_attempts) if l3_verdicts is not None else None

    blocking_reasons: list[str] = []
    if not mix_ok:
        blocking_reasons.append("mix_manifest:not_ok")
    if not l1["passed"]:
        blocking_reasons.extend(f"L1_sim:{r}" for r in l1["reasons"])
    if l2 is not None:
        if not l2["passed"]:
            blocking_reasons.extend(f"L2_shadow:{r}" for r in l2["reasons"])
    else:
        if not drift_ok:
            blocking_reasons.append("L2_shadow:camera_drift_ok")
        if l3_verdicts is not None or l3_attempts is not None:
            blocking_reasons.append("L2_shadow:missing_required_stage")
    if l3 is not None:
        if not l3["passed"]:
            blocking_reasons.extend(f"L3_limited_real:{r}" for r in l3["reasons"])
    elif l3_attempts is not None:
        fg_count, attempts_err = _check_attempts_false_green(l3_attempts)
        if attempts_err is not None:
            blocking_reasons.append(f"L3_limited_real:{attempts_err}")
        elif fg_count > 0:
            blocking_reasons.append("L3_limited_real:no_false_green")

    if blocking_reasons:
        recommended_tier, reflux_ready = "blocked", False
    elif l2 is None:
        recommended_tier, reflux_ready = "L2_shadow", False
    elif l3 is None:
        recommended_tier, reflux_ready = "L3_limited_real_proposal", False
    else:
        recommended_tier, reflux_ready = "L3_verified", True

    receipt = {
        "schema": SCHEMA,
        "authority": "proposal_only",
        "allow_direct_actuation": False,
        "mix_ok": mix_ok,
        "recommended_tier": recommended_tier,
        "reflux_ready": reflux_ready,
        "stages": {"L1_sim": l1, "L2_shadow": l2, "L3_limited_real": l3},
        "blocking_reasons": blocking_reasons,
    }
    _write_receipt(receipt, out_dir)
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate OMX ACT policy promotion ladder (L1 -> L2 -> L3).")
    parser.add_argument("--mix-manifest", type=Path, default=None, help="Path to mix manifest JSON")
    parser.add_argument("--round-json", type=Path, default=None, help="Path to ladder round JSON")
    parser.add_argument("--shadow-jsonl", type=Path, default=None, help="Path to act-shadow JSONL")
    parser.add_argument("--feedback-report", type=Path, default=None, help="Path to feedback_report.json")
    parser.add_argument("--l3-verdicts", type=Path, default=None, help="Path to L3 verdicts JSON or JSONL")
    parser.add_argument("--l3-attempts", type=Path, default=None, help="Path to L3 attempts JSON or JSONL")
    parser.add_argument("--camera-drift-blocked", action="store_true", help="Flag camera drift check as failed")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory to write promotion_receipt.json")
    parser.add_argument("--strict", action="store_true", help="Exit 2 when recommended_tier is blocked")
    args = parser.parse_args(argv)

    try:
        receipt = evaluate_promotion_pipeline(
            mix_manifest=_load_json(args.mix_manifest) if args.mix_manifest else None,
            round_record=_load_json(args.round_json) if args.round_json else None,
            shadow_rows=_load_jsonl(args.shadow_jsonl) if args.shadow_jsonl else None,
            feedback_report=_load_json(args.feedback_report) if args.feedback_report else None,
            l3_verdicts=_load_records(args.l3_verdicts, "verdicts") if args.l3_verdicts else None,
            l3_attempts=_load_records(args.l3_attempts, "attempts") if args.l3_attempts else None,
            camera_drift_ok=not args.camera_drift_blocked,
            out_dir=args.out_dir,
        )
    except (OSError, ValueError, TypeError) as exc:
        receipt = {
            "schema": SCHEMA,
            "authority": "proposal_only",
            "allow_direct_actuation": False,
            "mix_ok": False,
            "recommended_tier": "blocked",
            "reflux_ready": False,
            "stages": {"L1_sim": None, "L2_shadow": None, "L3_limited_real": None},
            "blocking_reasons": [f"input_load_error: {type(exc).__name__}: {exc}"],
        }
        _write_receipt(receipt, args.out_dir)
        print(json.dumps(receipt, indent=2))
        return 2

    print(json.dumps(receipt, indent=2))
    return 2 if (args.strict and receipt["recommended_tier"] == "blocked") else 0


if __name__ == "__main__":
    raise SystemExit(main())
