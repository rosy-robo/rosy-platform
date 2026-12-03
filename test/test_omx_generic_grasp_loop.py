"""Tests for tools/sim/omx_generic_grasp_loop.py (proposal-only Real2Sim grasp loop)."""
import copy
import json
from pathlib import Path
import sys

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/sim"))
sys.path.insert(0, str(ROOT / "deploy/robot/omx"))

import cell_camera_sources as ccs  # noqa: E402
import cell_free_source as cfs  # noqa: E402
import omx_generic_grasp_loop as loop  # noqa: E402
import omx_sim_real_mirror as mirror  # noqa: E402
import omx_two_arm_sites as sites  # noqa: E402
from test_omx_cell_auto_pick import CATALOG, CONFIG, ROI, Cell, biased_map, cal, tray_pixel  # noqa: E402, F401
from test_omx_cell_free_source import HEIGHT_M, SURFACE_Z, clipped_config  # noqa: E402


OFF_BOX = {"x": 0.072, "y": 0.120, "long": 30.0, "length": 44, "width": 19}


def _textured_frame(cell: Cell) -> np.ndarray:
    """Keep ROI clean for object segmentation while giving strong static features for drift detection."""
    img = cell.frame("top")
    for x in range(20, 620, 32):
        cv2.line(img, (x, 12), (x + 18, 192), (35, 110, 175), 2)
    for y in range(24, 192, 28):
        cv2.line(img, (20, y), (620, y), (200, 180, 120), 2)
    for cx, cy in ((360, 260), (460, 320), (540, 390), (410, 410)):
        cv2.circle(img, (cx, cy), 18, (60, 90, 140), 3)
        cv2.rectangle(img, (cx - 28, cy - 12), (cx + 28, cy + 12), (180, 140, 80), 2)
    return img


def _mock_depth(monkeypatch, img: np.ndarray, *, top_mm: float = 28.0, surface_z_m: float = SURFACE_Z) -> None:
    box = (img == (60, 160, 60)).all(axis=2)
    monkeypatch.setattr(cfs, "_depth_frames", lambda config, n: (np.zeros((7, 480, 640), np.uint16), {}))

    def heights(frame, colour, cam):
        h = np.zeros((480, 640))
        h[box] = top_mm
        return h, np.eye(3), [], (HEIGHT_M - surface_z_m) * 1000.0

    monkeypatch.setattr(cfs, "_frame_heights", heights)


def _calibration_for_xy(tmp_path: Path, anchor: str, target_xy: tuple[float, float]) -> dict:
    tx, ty = target_xy
    pts = [
        (tray_pixel(x, y), (tx + (x - OFF_BOX["x"]), ty + (y - OFF_BOX["y"])))
        for x in (0.05, 0.072, 0.094)
        for y in (0.08, 0.106, 0.132)
    ]
    path = tmp_path / "cal_belt.json"
    cal.save(path, anchor, {"homography": cal.fit(pts).tolist(), "loo_error_mm": {"max": 0.1, "mean": 0.1}, "points": []})
    return cal.load(path)


def test_drift_gate_blocks_shifted_textured_top_frame(tmp_path):
    ref_top = _textured_frame(Cell([OFF_BOX]))
    mat = np.float32([[1, 0, 10], [0, 1, 6]])
    shifted_top = cv2.warpAffine(ref_top, mat, (640, 480), borderMode=cv2.BORDER_WRAP)

    cfg = clipped_config(tmp_path)
    data = cal.load(biased_map(tmp_path))
    data["sites"]["plate"] = data["sites"]["pinky"]

    res = loop.run_plan_and_preflight(
        {"top": lambda: shifted_top},
        reference_frames={"top": ref_top},
        config=cfg,
        calibration=data,
        anchor="plate",
        roi=ROI,
        catalog=CATALOG,
        out_dir=tmp_path,
    )
    assert res["schema"] == loop.PROPOSAL_SCHEMA
    assert res["ok"] is False
    assert res["stage"] == "drift_gate"
    assert res["verdict"] == "calibration_invalid"
    assert res["drift_gate"]["allow_motion"] is False
    assert "top" in res["drift_gate"]["blocked_cameras"]
    assert not (tmp_path / "proposal.json").exists()


def test_clean_textured_off_catalog_box_mocked_preflight_ready(tmp_path, monkeypatch):
    top_img = _textured_frame(Cell([OFF_BOX]))
    _mock_depth(monkeypatch, top_img, top_mm=28.0)

    cfg = clipped_config(tmp_path)
    data = cal.load(biased_map(tmp_path))
    data["sites"]["plate"] = data["sites"]["pinky"]
    adapter = ccs.SourceCellAdapter({"top": lambda: top_img.copy()})

    seen = {}

    def fake_preflight(ad_hoc_obj, arm="arm_a", *, preset=mirror.PRESET, top_frame=None, out_dir=None, **kw):
        seen["ad_hoc_obj"] = ad_hoc_obj
        seen["arm"] = arm
        seen["preset"] = preset
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path / "preview_top.png"), top_frame)
        return {
            "ok": True,
            "backend": "mujoco",
            "sim_checked": True,
            "arm": arm,
            "object_id": ad_hoc_obj["id"],
            "ik_ok": True,
            "collision_free": True,
            "lifted_mm": 42.0,
            "preview_png": str(out_path / "preview_top.png"),
        }

    monkeypatch.setattr(mirror, "preflight_ad_hoc_grasp", fake_preflight)

    res = loop.run_plan_and_preflight(
        adapter,
        reference_frames={"top": top_img.copy()},
        config=cfg,
        calibration=data,
        anchor="plate",
        roi=ROI,
        catalog=CATALOG,
        arm="arm_a",
        out_dir=tmp_path,
        reach_fn=lambda *a: True,  # the stage 3 IK is not what these tests are about
        code_sha="a" * 40,
    )

    assert res["schema"] == loop.PROPOSAL_SCHEMA
    assert res["ok"] is True
    assert res["stage"] == "ready"
    assert res["drift_gate"]["allow_motion"] is True
    assert res["wrist_mode"] == "foreground"
    assert res["ad_hoc_object"]["id"] == "generic_rigid"
    assert res["ad_hoc_object"]["height_mm"] == pytest.approx(28.0, abs=0.2)
    assert res["ad_hoc_object"]["size_mm"][0] == pytest.approx(44.0, abs=3.0)
    assert res["ad_hoc_object"]["size_mm"][1] == pytest.approx(19.0, abs=3.0)
    assert seen["ad_hoc_obj"] == res["ad_hoc_object"]

    rec = res["policy_dataset_record"]
    assert rec["schema"] == loop.DATASET_SCHEMA
    assert rec["domain"] == "real"
    assert rec["arm"] == "arm_a"
    assert rec["cameras"] == ["top"]
    assert rec["object_id"] == "generic_rigid"
    assert rec["generic_rigid"] is True
    assert rec["sim_preflight_ok"] is True
    assert rec["sim_backend"] == "mujoco"
    assert rec["skill"] == "grasp"

    proposal_file = tmp_path / "proposal.json"
    assert proposal_file.is_file()
    assert json.loads(proposal_file.read_text(encoding="utf-8"))["stage"] == "ready"
    assert (tmp_path / "preview_top.png").is_file()


def test_clean_textured_off_catalog_box_real_preflight_ik_and_preview(tmp_path, monkeypatch):
    layout = sites.Layout(preset=mirror.PRESET)
    belt_xy = tuple(layout.sites["belt"]["xy"])
    belt_z = float(layout.belt_top)

    top_img = _textured_frame(Cell([OFF_BOX]))
    _mock_depth(monkeypatch, top_img, top_mm=28.0, surface_z_m=belt_z)
    monkeypatch.setitem(sys.modules, "mujoco", None)

    cfg = copy.deepcopy(clipped_config(tmp_path))
    cfg["sites"]["plate"]["surface_z"] = belt_z
    cfg["sites"]["plate"]["z"] = belt_z + 0.015
    data = _calibration_for_xy(tmp_path, "plate", belt_xy)
    adapter = ccs.SourceCellAdapter({"top": lambda: top_img.copy()})

    res = loop.run_plan_and_preflight(
        adapter,
        reference_frames={"top": top_img.copy()},
        config=cfg,
        calibration=data,
        anchor="plate",
        roi=ROI,
        catalog=CATALOG,
        arm="arm_a",
        out_dir=tmp_path,
        reach_fn=lambda *a: True,  # the stage 3 IK is not what these tests are about
        code_sha="a" * 40,
    )

    assert res["drift_gate"]["allow_motion"] is True
    assert res["preflight"]["ik_ok"] is True
    assert res["preflight"]["backend"] == "kin_only"
    assert res["stage"] == "preflight"
    assert res["ok"] is False
    assert res["wrist_mode"] == "foreground"
    assert res["policy_dataset_record"]["generic_rigid"] is True
    assert res["policy_dataset_record"]["skill"] == "grasp"
    assert (tmp_path / "preview_top.png").is_file()
    assert (tmp_path / "proposal.json").is_file()


def test_post_attempt_feedback_blocks_false_green_and_promotes_clean(tmp_path):
    out_fg = tmp_path / "fg"
    res_fg = loop.run_post_attempt_feedback(
        [
            {
                "attempt_id": "a1",
                "outcome": "failed",
                "sim_preflight": {"ok": True},
                "fail_class": "slip_or_drop",
                "generic_rigid": True,
            }
        ],
        base_dr={"friction_scale_range": [0.8, 1.2]},
        base_metrics={"success_rate": 0.8, "mean_rms_deg": 1.0},
        cand_metrics={"episodes": 5, "success_rate": 0.9, "false_green_count": 1, "mean_rms_deg": 1.1},
        out_dir=out_fg,
    )
    assert res_fg["report"]["summary"]["false_green_count"] == 1
    assert res_fg["report"]["promote_allowed"] is False
    assert res_fg["promotion"]["promote"] is False
    assert res_fg["promotion"]["checks"]["no_false_green"] is False
    assert (out_fg / "feedback_report.json").is_file()
    dr_fg = json.loads((out_fg / "dr_next.json").read_text(encoding="utf-8"))
    assert dr_fg["friction_scale_range"][0] < 0.8

    out_clean = tmp_path / "clean"
    clean_attempts = [
        {"attempt_id": f"c{i}", "outcome": "ok", "sim_preflight": {"ok": True}, "generic_rigid": True}
        for i in range(3)
    ]
    res_clean = loop.run_post_attempt_feedback(
        clean_attempts,
        base_dr={"friction_scale_range": [0.8, 1.2]},
        base_metrics={"success_rate": 0.8, "mean_rms_deg": 1.0},
        cand_metrics={"episodes": 5, "success_rate": 0.92, "false_green_count": 0, "mean_rms_deg": 1.05, "camera_drift_ok": True},
        out_dir=out_clean,
    )
    assert res_clean["report"]["summary"]["false_green_count"] == 0
    assert res_clean["report"]["promote_allowed"] is True
    assert res_clean["promotion"]["promote"] is True
    assert (out_clean / "feedback_report.json").is_file()
    dr_clean = json.loads((out_clean / "dr_next.json").read_text(encoding="utf-8"))
    assert dr_clean["friction_scale_range"] == [0.8, 1.2]

    res_no_gate = loop.run_post_attempt_feedback(clean_attempts)
    assert "promotion" not in res_no_gate


def test_generic_grasp_loop_is_read_only_no_command_primitives():
    source = Path(loop.__file__).read_text(encoding="utf-8")
    for word in ("act(", "torque", "send(", "requests", "socket"):
        assert word not in source
