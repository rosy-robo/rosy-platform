"""Tests for deploy/robot/omx/cell_camera_drift_gate.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

ROOT = Path(__file__).resolve().parents[1]
OMX = ROOT / "deploy" / "robot" / "omx"
if str(OMX) not in sys.path:
    sys.path.insert(0, str(OMX))

import cell_camera_drift_gate as gate  # noqa: E402
import cell_camera_sources as ccs  # noqa: E402


def _textured_canvas(h: int = 180, w: int = 220, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = rng.integers(30, 220, size=(h, w, 3), dtype=np.uint8)
    for y in range(20, h - 20, 32):
        for x in range(20, w - 20, 32):
            cv2.rectangle(img, (x, y), (x + 14, y + 14), (240, 60, 40), 2)
            cv2.circle(img, (x + 7, y + 7), 4, (40, 220, 240), -1)
    return img


def _shifted_pair(dx: int = 0, dy: int = 0, h: int = 140, w: int = 180) -> tuple[np.ndarray, np.ndarray]:
    pad = 20
    canvas = _textured_canvas(h + 2 * pad, w + 2 * pad)
    ref = canvas[pad : pad + h, pad : pad + w].copy()
    live = canvas[pad - dy : pad - dy + h, pad - dx : pad - dx + w].copy()
    return ref, live


def test_check_anchor_drift_clean_and_drifted() -> None:
    ref = np.array([[10.0, 20.0], [110.0, 20.0], [110.0, 120.0], [10.0, 120.0]])
    clean = ref + np.array([1.0, 1.5])
    res_ok = gate.check_anchor_drift(ref, clean, camera="top")
    assert res_ok["schema"] == gate.SCHEMA
    assert res_ok["verdict"] == "ok"
    assert res_ok["allow_motion"] is True
    assert res_ok["shift_px"] == pytest.approx(1.80, abs=0.05)

    drifted = ref + np.array([3.5, 0.0])
    res_bad = gate.check_anchor_drift(ref, drifted, camera="top")
    assert res_bad["verdict"] == "calibration_invalid"
    assert res_bad["allow_motion"] is False
    assert res_bad["shift_px"] == pytest.approx(3.5, abs=0.01)

    res_wrist = gate.check_anchor_drift(ref, drifted, camera="wrist")
    assert res_wrist["verdict"] == "ok"
    assert res_wrist["allow_motion"] is True


def test_check_anchor_drift_non_rigid_and_invalid_inputs() -> None:
    ref = np.array([[0.0, 0.0], [100.0, 0.0], [100.0, 100.0], [0.0, 100.0]])
    warped = ref.copy()
    warped[0, 0] += 3.0
    warped[1, 0] -= 3.0
    res_warped = gate.check_anchor_drift(ref, warped, camera="top")
    assert res_warped["verdict"] == "calibration_invalid"
    assert res_warped["allow_motion"] is False
    assert res_warped["residual_px"] == pytest.approx(3.0, abs=0.01)

    too_few = ref[:2]
    assert gate.check_anchor_drift(too_few, too_few)["allow_motion"] is False

    with_nan = ref.copy()
    with_nan[1, 1] = np.nan
    assert gate.check_anchor_drift(ref, with_nan)["allow_motion"] is False

    dups = np.array([[0.0, 0.0], [0.0, 0.0], [10.0, 0.0], [0.0, 10.0]])
    assert gate.check_anchor_drift(dups, dups)["allow_motion"] is False

    assert gate.check_anchor_drift(ref, ref[:3])["allow_motion"] is False
    assert gate.check_anchor_drift(None, ref)["allow_motion"] is False


def test_check_frame_drift_clean_shifted_blank_and_mismatch() -> None:
    ref, same = _shifted_pair(0, 0)
    res_ok = gate.check_frame_drift(ref, same, camera="top")
    assert res_ok["verdict"] == "ok"
    assert res_ok["allow_motion"] is True
    assert res_ok["shift_px"] < 0.5
    assert res_ok["response"] >= 0.25

    ref, shifted = _shifted_pair(6, 0)
    res_drift = gate.check_frame_drift(ref, shifted, camera="top")
    assert res_drift["verdict"] == "calibration_invalid"
    assert res_drift["allow_motion"] is False
    assert res_drift["shift_px"] == pytest.approx(6.0, abs=0.75)

    roi_ok = gate.check_frame_drift(ref, same, roi=(20, 20, 140, 120), camera="top")
    assert roi_ok["allow_motion"] is True
    roi_bad = gate.check_frame_drift(ref, same, roi=(0, 0, 999, 999), camera="top")
    assert roi_bad["verdict"] == "calibration_invalid"
    assert roi_bad["allow_motion"] is False

    blank = np.full_like(ref, 128)
    res_blank = gate.check_frame_drift(blank, blank, camera="top", min_response=0.25)
    assert res_blank["verdict"] == "calibration_invalid"
    assert res_blank["allow_motion"] is False

    smaller = ref[:80, :80].copy()
    res_mismatch = gate.check_frame_drift(ref, smaller, camera="top")
    assert res_mismatch["verdict"] == "calibration_invalid"
    assert res_mismatch["allow_motion"] is False


def test_gate_bundle_with_source_cell_adapter_and_monitor(tmp_path: Path) -> None:
    ref_top, live_top = _shifted_pair(0, 0)
    ref_side, live_side_clean = _shifted_pair(0, 0)
    _, live_side_shifted = _shifted_pair(6, 0)
    ref_wrist, live_wrist = _shifted_pair(1, 0)

    refs = {"top": ref_top, "side": ref_side, "wrist": ref_wrist}

    clean_adapter = ccs.SourceCellAdapter({
        "top": lambda: live_top,
        "side": lambda: live_side_clean,
        "wrist": lambda: live_wrist,
    })
    res_clean = gate.gate_bundle(refs, clean_adapter)
    assert res_clean["verdict"] == "ok"
    assert res_clean["allow_motion"] is True
    assert res_clean["blocked_cameras"] == []

    shifted_adapter = ccs.SourceCellAdapter({
        "top": lambda: live_top,
        "side": lambda: live_side_shifted,
        "wrist": lambda: live_wrist,
    })
    mon_cfg = {"work_dir": str(tmp_path), "arm_id": "arm_s"}
    res_shifted = gate.gate_bundle(refs, shifted_adapter, monitor_config=mon_cfg)
    assert res_shifted["verdict"] == "calibration_invalid"
    assert res_shifted["allow_motion"] is False
    assert res_shifted["blocked_cameras"] == ["side"]
    assert res_shifted["cameras"]["top"]["allow_motion"] is True

    rows = [json.loads(line) for line in (tmp_path / "cal-monitor.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3
    assert {r["camera"]: r["accepted"] for r in rows} == {"top": True, "side": False, "wrist": True}

    def _fail_cam() -> np.ndarray:
        raise ccs.CameraSourceError("usb disconnected")

    err_adapter = ccs.SourceCellAdapter({
        "top": lambda: live_top,
        "side": _fail_cam,
        "wrist": lambda: live_wrist,
    })
    res_err = gate.gate_bundle(refs, err_adapter)
    assert res_err["verdict"] == "calibration_invalid"
    assert res_err["allow_motion"] is False
    assert res_err["blocked_cameras"] == ["side"]

    dict_res = gate.gate_bundle(refs, {"top": {"bgr": live_top}, "side": live_side_clean, "wrist": live_wrist})
    assert dict_res["allow_motion"] is True
