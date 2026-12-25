"""cell_object_model: depth height grid -> rosy.omx-object-model.v1 (box, cylinder, irregular, noise, ROI border)."""
import math
import sys
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")
sys.path.insert(0, str(Path(__file__).parents[1] / "deploy/robot/omx"))
import cell_object_model as com

MM_PER_PX, ORIGIN = 0.5, np.array([100.0, -50.0])
SURFACE_MM = 45.0


def px_to_mm(p, z_m):
    px_to_mm.z.append(z_m)
    return np.asarray(p, float) * MM_PER_PX + ORIGIN


px_to_mm.z = []


def grid(shapes, size=(240, 320), noise=0.0, nan_share=0.0, seed=0):
    """Heights over the surface; shapes are (polygon_in_mm, height_mm). 0 outside, optional noise and no-return speckle."""
    g = np.zeros(size)
    for poly, h in shapes:
        px = ((np.asarray(poly, float) - ORIGIN) / MM_PER_PX).round().astype(np.int32)
        m = np.zeros(size, np.uint8)
        cv2.fillPoly(m, [px], 1)
        g[m.astype(bool)] = h(np.nonzero(m)) if callable(h) else h
    rng = np.random.default_rng(seed)
    g += rng.normal(0, noise, size) if noise else 0.0
    if nan_share:
        g[rng.random(size) < nan_share] = np.nan
    return g


def rect(cx, cy, length, width, yaw_deg):
    a = math.radians(yaw_deg)
    u, v = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    c = np.array([cx, cy])
    return [c + s * length / 2 * u + t * width / 2 * v for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def model(g, **kw):
    return com.object_model(g, px_to_mm, SURFACE_MM, **kw)


@pytest.mark.parametrize("yaw", [0.0, 30.0, -60.0, 80.0])
def test_box_size_yaw_height_and_contract(yaw):
    m = model(grid([(rect(180, 20, 60, 30, yaw), 30.0)]), arm="arm_b", observation_id="obs-1")
    assert com.validate_object_model(m) == [] and m["issues"] == [] and m["shape"] == "box"
    (length, width, height), c = m["obb"]["size_mm"], m["obb"]["center_mm"]
    assert length == pytest.approx(60, abs=2) and width == pytest.approx(30, abs=2) and height == pytest.approx(30, abs=0.5)
    d = (m["obb"]["yaw_deg"] - yaw + 90) % 180 - 90
    assert abs(d) < 2.5 and -90 < m["obb"]["yaw_deg"] <= 90
    assert c[:2] == pytest.approx([180, 20], abs=1.5) and c[2] == pytest.approx(SURFACE_MM + 15, abs=0.5)
    assert m["top_z_mm"] == pytest.approx(SURFACE_MM + 30, abs=0.5) and m["base_z_mm"] == SURFACE_MM
    assert m["source"]["observation_id"] == "obs-1" and m["arm"] == "arm_b" and m["confidence"] > 0.8
    h = np.array(m["hull_xy_mm"])
    assert len(h) >= 3 and 0.5 * (h[:, 0] @ np.roll(h[:, 1], -1) - h[:, 1] @ np.roll(h[:, 0], -1)) > 0  # CCW
    assert px_to_mm.z[-1] == pytest.approx((SURFACE_MM + 30) / 1000, abs=5e-4)  # parallax at the top height


def test_cylinder_is_a_cylinder():
    t = np.linspace(0, 2 * math.pi, 90, endpoint=False)
    m = model(grid([(np.c_[180 + 20 * np.cos(t), 20 + 20 * np.sin(t)], 40.0)]))
    assert m["issues"] == [] and m["shape"] == "cylinder"
    assert m["obb"]["size_mm"][0] == pytest.approx(40, abs=2) and m["obb"]["size_mm"][1] == pytest.approx(40, abs=2)


def test_l_shape_is_irregular_and_its_hull_covers_the_notch():
    ell = [(150, 0), (210, 0), (210, 20), (170, 20), (170, 60), (150, 60)]
    m = model(grid([(ell, 25.0)]))
    assert m["issues"] == [] and m["shape"] == "irregular"
    h = np.array(m["hull_xy_mm"])
    assert cv2.pointPolygonTest(h.astype(np.float32).reshape(-1, 1, 2), (185.0, 25.0), False) >= 0  # the notch is inside the hull


def test_tilted_top_reads_the_high_end_as_top():
    ramp = lambda rc: 20.0 + 20.0 * (rc[1] - rc[1].min()) / (rc[1].max() - rc[1].min())
    m = model(grid([(rect(180, 20, 60, 30, 0), ramp)]))
    assert m["issues"] == [] and 36 <= m["obb"]["size_mm"][2] <= 40


def test_noise_holes_and_speckle_do_not_break_the_box():
    g = grid([(rect(180, 20, 60, 30, 20), 30.0)], noise=1.5, nan_share=0.1, seed=3)
    g[100:106, 150:156] = np.nan  # a block with no return inside the box (deep ROI hole)
    m = model(g)
    assert m["issues"] == [] and m["shape"] == "box" and m["confidence"] > 0.5
    assert m["obb"]["size_mm"][0] == pytest.approx(60, abs=3) and m["obb"]["size_mm"][2] == pytest.approx(30, abs=3)


def test_object_at_the_roi_edge_is_refused():
    m = model(grid([(rect(105, 20, 60, 30, 0), 30.0)]))  # runs past the left edge of the grid
    assert "touches_roi_border" in m["issues"] and m["confidence"] <= 0.3
    assert com.validate_object_model(m) == []  # a refusal is still well formed


@pytest.mark.parametrize("g,issue", [
    (np.zeros((60, 60)), "no_object_above_surface"),
    (np.full((60, 60), np.nan), "no_depth_returns"),
    (np.full((60, 60), -30.0), "height_below_floor"),
])
def test_empty_scenes_refuse_with_a_reason(g, issue):
    m = model(g)
    assert m["issues"] == [issue] and com.validate_object_model(m) == []


def test_too_few_points_and_too_many_holes_and_height_limit():
    assert "too_few_points" in model(grid([(rect(180, 20, 2, 2, 0), 30.0)]))["issues"]
    g = grid([(rect(180, 20, 60, 30, 0), 30.0)])
    g[(np.arange(240)[:, None] + np.arange(320)[None, :]) % 2 == 0] = np.nan  # half the pixels have no return
    assert "too_many_holes" in model(g)["issues"]
    assert "height_implausible" in model(grid([(rect(180, 20, 60, 30, 0), 400.0)]))["issues"]


def test_validate_rejects_a_broken_model():
    m = model(grid([(rect(180, 20, 60, 30, 0), 30.0)]))
    assert com.validate_object_model(m) == []
    for key, bad in (("schema", "x"), ("frame", "world"), ("shape", "blob"), ("confidence", 1.5), ("hull_xy_mm", [[0, 0]])):
        assert com.validate_object_model({**m, key: bad}), key
    swapped = {**m, "obb": {**m["obb"], "size_mm": [30, 60, 30]}}
    assert any("length >= width" in p for p in com.validate_object_model(swapped))


CAM_Z, C_PX, C_MM = 145.0, np.array([20.0, 20.0]), np.array([0.0, 0.0])  # camera 100 mm over the surface (exaggerated perspective, a 20 mm box leans 6 mm), optical centre of the grid


def persp_px_to_mm(p, z_m):
    """Pinhole top camera: a point at height z shows magnified by (CAM_Z - surface) / (CAM_Z - z), so walls lean outward."""
    return C_MM + (np.asarray(p, float) - C_PX) * MM_PER_PX * (CAM_Z - z_m * 1000.0) / (CAM_Z - SURFACE_MM)


def persp_grid(poly_mm, height, size=(240, 320)):
    """Heights the camera sees: the box polygon is swept outward with height, the highest level wins, so wall pixels
    carry the height of the wall point they show (what the D435 returns), not the top height."""
    g = np.zeros(size)
    for z in np.arange(0.0, height + 0.01, 0.5):
        px = (C_PX + (np.asarray(poly_mm, float) - C_MM) / MM_PER_PX * (CAM_Z - SURFACE_MM) / (CAM_Z - SURFACE_MM - z)).round().astype(np.int32)
        m = np.zeros(size, np.uint8)
        cv2.fillPoly(m, [px], 1)
        g[m.astype(bool)] = z
    return g


@pytest.mark.parametrize("centre", [(50, 40), (60, 30)])
def test_side_walls_seen_in_perspective_land_on_the_real_edges(centre):
    g = persp_grid(rect(*centre, 60, 30, 30), 20.0)
    m = com.object_model(g, persp_px_to_mm, SURFACE_MM)
    assert m["issues"] == [] and m["shape"] == "box"
    assert m["obb"]["size_mm"][:2] == pytest.approx([60, 30], abs=2.5) and m["obb"]["center_mm"][:2] == pytest.approx(centre, abs=2.5)
    assert (m["obb"]["yaw_deg"] - 30 + 90) % 180 - 90 == pytest.approx(0, abs=3)
    # the old reading, every pixel at the top height, put the leaning walls outside the box: 6-10 mm too big (CI 2026-12-04)
    naive = com.object_model(g, lambda p, z: persp_px_to_mm(p, (SURFACE_MM + 20) / 1000), SURFACE_MM)
    assert naive["obb"]["size_mm"][0] - 60 > 3 or naive["obb"]["size_mm"][1] - 30 > 3
