"""cell_grasp_candidates: object-model.v1 -> ranked top-down grasp candidates, proposal only (no simulator)."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/robot/omx"))
import cell_grasp_candidates as gc  # noqa: E402


def hull_box(cx, cy, length, width, yaw_deg):
    import math
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    pts = [(-length / 2, -width / 2), (length / 2, -width / 2), (length / 2, width / 2), (-length / 2, width / 2)]
    return [[cx + x * c - y * s, cy + x * s + y * c] for x, y in pts]


def model(shape="box", size=(60.0, 30.0, 30.0), center=(150.0, 0.0), yaw=0.0, **kw):
    d = {"schema": "rosy.omx-object-model.v1", "arm": "arm_a", "frame": "arm_mm", "source": {"observation_id": "o1", "calibration_digest": None, "camera": "top"},
         "points": 900, "obb": {"center_mm": [*center, 15.0], "size_mm": list(size), "yaw_deg": yaw}, "top_z_mm": 30.0, "base_z_mm": 0.0,
         "hull_xy_mm": hull_box(*center, size[0], size[1], yaw), "shape": shape, "confidence": 0.9, "catalog_match": None, "issues": []}
    return {**d, **kw}


def reach(x, y, z, yaw_deg):
    """Stand-in cell IK: inside a 0.28 m radius in front of the base."""
    return x > 0 and (x * x + y * y) ** 0.5 < 0.28


def test_box_gives_both_axes_and_flags():
    out = gc.grasp_candidates(model(), reach_fn=reach)
    assert out["schema"] == gc.SCHEMA_OUT and out["allow_direct_actuation"] is False and out["needs_sim_verify"] is True
    assert sorted(c["width_mm"] for c in out["candidates"]) == [30.0, 60.0]
    best = out["candidates"][0]
    assert best["width_mm"] == 30.0 and best["approach"] == "top" and best["reach_ok"] is True and best["collision_ok"] is None
    assert "collision_unchecked" in best["reasons"] and best["tcp_mm"][:2] == pytest.approx([150.0, 0.0], abs=0.1)
    assert best["jaw_width_mm"] == pytest.approx(30.0 + 2 * gc.default_config()["preferred_margin_mm"])


def test_cylinder_closes_at_any_yaw():
    d = model("cylinder", size=(40.0, 40.0, 30.0), yaw=0.0)
    import math
    d["hull_xy_mm"] = [[150 + 20 * math.cos(math.radians(a)), 20 * math.sin(math.radians(a))] for a in range(0, 360, 10)]
    out = gc.grasp_candidates(d)
    assert len({c["close_dir_deg"] for c in out["candidates"]}) >= 4
    assert all(c["width_mm"] == pytest.approx(40.0, abs=1.0) for c in out["candidates"])


def test_too_wide_rejected():
    out = gc.grasp_candidates(model(size=(120.0, 90.0, 30.0)))
    assert not out["candidates"] and {r for c in out["rejected"] for r in c["reasons"]} == {"width_beyond_jaw_opening"}


def test_out_of_reach_rejected():
    out = gc.grasp_candidates(model(center=(1500.0, 0.0)), reach_fn=reach)
    assert not out["candidates"] and all("out_of_reach" in c["reasons"] for c in out["rejected"])


def test_reach_unchecked_without_reach_fn():
    out = gc.grasp_candidates(model(center=(1500.0, 0.0)))
    assert out["candidates"] and all(c["reach_ok"] is None and "reach_unchecked" in c["reasons"] for c in out["candidates"])


def test_model_with_issues_refused():
    out = gc.grasp_candidates(model(issues=["too_few_points"]))
    assert out["refused"] and "model_has_issues" in out["refuse_reasons"] and not out["candidates"] and out["allow_direct_actuation"] is False


def test_fixed_box_collision_rejects_candidate():
    near = [120.0, -60.0, 0.0, 180.0, -20.0, 50.0]  # beside the 60 mm axis grasp's finger on -y, clear of the 60 mm-wide closing along x
    out = gc.grasp_candidates(model(), {"fixed_boxes_mm": [near]}, reach)
    assert all(c["collision_ok"] is True for c in out["candidates"]) and any("collision_fixed_box_0" in c["reasons"] for c in out["rejected"])


def test_ranking_deterministic():
    a, b = gc.grasp_candidates(model()), gc.grasp_candidates(copy.deepcopy(model()))
    assert a == b and [c["score"] for c in a["candidates"]] == sorted((c["score"] for c in a["candidates"]), reverse=True)
