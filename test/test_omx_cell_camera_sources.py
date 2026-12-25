"""Tests for deploy/robot/omx/cell_camera_sources.py."""
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy/robot/omx"))
import cell_camera_sources as ccs  # noqa: E402
import cell_wrist as cw  # noqa: E402


def _make_bgr(color=(40, 190, 50), h=120, w=160):
    img = np.full((h, w, 3), (90, 90, 90), dtype=np.uint8)
    cv2.rectangle(img, (w // 4, h // 4), (3 * w // 4, 3 * h // 4), color, -1)
    return img


def _encode_jpg(img):
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_normalize_spec_inference_and_invalid_cases(tmp_path):
    assert ccs.normalize_spec(tmp_path / "img.png")["kind"] == "file"
    assert ccs.normalize_spec(str(tmp_path))["kind"] == "file"
    assert ccs.normalize_spec("https://cam.local/snap", role="ceiling")["kind"] == "http"
    assert ccs.normalize_spec("rtsp://10.0.0.2/stream")["kind"] == "opencv"
    assert ccs.normalize_spec("/dev/video2")["kind"] == "opencv"
    assert ccs.normalize_spec(0, source_id="usb0") == {"kind": "opencv", "device": 0, "role": "usb0", "source_id": "usb0"}
    fn = lambda: None  # noqa: E731
    assert ccs.normalize_spec(fn)["kind"] == "callable"
    assert ccs.normalize_spec({"fleet_url": "https://fleet", "source_id": "north"})["kind"] == "fleet"
    assert ccs.normalize_spec({"cell": object()})["kind"] == "cell"
    assert ccs.normalize_spec({"path": "/tmp/a.jpg"})["role"] == "free"

    for bad in ({}, {"kind": "bogus"}, True, 3.14):
        with pytest.raises(ccs.CameraSourceError):
            ccs.normalize_spec(bad)


def test_capture_file_directory_newest_and_depth_maps(tmp_path):
    old_img = tmp_path / "01_old.png"
    new_img = tmp_path / "02_new.JPG"
    ignored = tmp_path / "notes.txt"
    ignored.write_text("ignore")
    cv2.imwrite(str(old_img), _make_bgr((10, 20, 30)))
    cv2.imwrite(str(new_img), _make_bgr((200, 100, 50)))
    os.utime(old_img, ns=(1_000_000_000, 1_000_000_000))
    os.utime(new_img, ns=(2_000_000_000, 2_000_000_000))

    depth_dir = tmp_path / "depth"
    depth_dir.mkdir()
    depth_png = depth_dir / "depth.png"
    depth_u16 = np.array([[0, 500], [1000, 2000]], dtype=np.uint16)
    cv2.imwrite(str(depth_png), depth_u16)

    res = ccs.capture_frame({"path": str(tmp_path), "depth_path": str(depth_png), "depth_scale_mm": 0.5}, role="top")
    assert res["schema"] == ccs.SCHEMA and res["kind"] == "file" and res["role"] == "top"
    assert res["meta"]["path"] == str(new_img)
    assert res["bgr"].dtype == np.uint8 and res["bgr"].shape == (120, 160, 3)
    assert np.isnan(res["depth_mm"][0, 0])
    assert res["depth_mm"][0, 1] == pytest.approx(250.0)
    assert res["depth_mm"][1, 1] == pytest.approx(1000.0)

    depth_npy = depth_dir / "depth.npy"
    np.save(depth_npy, np.array([[100.0, -5.0], [np.nan, 400.0]], dtype=np.float32))
    res_npy = ccs.capture_frame({"path": str(old_img), "depth_path": str(depth_npy)})
    assert res_npy["depth_mm"][0, 0] == pytest.approx(100.0)
    assert np.isnan(res_npy["depth_mm"][0, 1]) and np.isnan(res_npy["depth_mm"][1, 0])


def test_capture_http_and_corrupt_bytes(monkeypatch):
    jpg = _encode_jpg(_make_bgr())
    seen = {}

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None, context=None):
        seen["headers"] = dict(req.header_items())
        seen["timeout"] = timeout
        return FakeResp(jpg)

    monkeypatch.setattr(ccs.urllib.request, "urlopen", fake_urlopen)
    out = ccs.capture_frame({"url": "http://cam.local/frame.jpg", "headers": {"X-Test": "1"}, "timeout_s": 2.5}, role="side")
    assert out["kind"] == "http" and out["bgr"].shape == (120, 160, 3)
    assert seen["headers"].get("X-test") == "1" and seen["timeout"] == 2.5

    monkeypatch.setattr(ccs.urllib.request, "urlopen", lambda req, timeout=None, context=None: FakeResp(b"corrupt"))
    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame("http://cam.local/bad.jpg")


def test_capture_fleet(monkeypatch, tmp_path):
    saved = tmp_path / "fleet.jpg"
    cv2.imwrite(str(saved), _make_bgr())
    monkeypatch.setattr(ccs.cell_site_camera, "fleet_frame", lambda conf, out_dir: {"path": str(saved), "source": "north", "at": 1.0})
    out = ccs.capture_frame({"fleet_url": "https://fleet", "token_file": "/t", "source_id": "north"}, scratch_dir=tmp_path)
    assert out["kind"] == "fleet" and out["bgr"].shape == (120, 160, 3)

    monkeypatch.setattr(ccs.cell_site_camera, "fleet_frame", lambda conf, out_dir: {"frame": None, "why": "offline"})
    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame({"fleet_url": "https://fleet", "source_id": "north"})


def test_capture_opencv_always_releases(monkeypatch):
    state = {"released": False, "reads": 0, "props": {}}

    class FakeCap:
        def __init__(self, fail_read=False):
            self._fail = fail_read

        def isOpened(self):
            return True

        def set(self, prop, val):
            state["props"][prop] = val

        def read(self):
            state["reads"] += 1
            if self._fail:
                return False, None
            return True, _make_bgr()

        def release(self):
            state["released"] = True

    monkeypatch.setattr(ccs.cv2, "VideoCapture", lambda dev: FakeCap(fail_read=False))
    out = ccs.capture_frame({"device": 0, "width": 640, "height": 480, "warmup_frames": 2})
    assert out["kind"] == "opencv" and state["released"] and state["reads"] == 3
    assert state["props"][cv2.CAP_PROP_FRAME_WIDTH] == 640.0

    state.update(released=False, reads=0)
    monkeypatch.setattr(ccs.cv2, "VideoCapture", lambda dev: FakeCap(fail_read=True))
    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame(0)
    assert state["released"]


def test_capture_cell_callable_and_fail_closed(tmp_path):
    img = _make_bgr()
    depth = np.full((120, 160), 350.0, dtype=np.float32)

    cell = SimpleNamespace(frame=lambda name: img if name == "wrist" else np.empty((0, 0, 3), np.uint8))
    assert ccs.capture_frame({"cell": cell, "camera": "wrist"})["bgr"].shape == (120, 160, 3)
    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame({"cell": cell, "camera": "bad"})

    assert ccs.capture_frame(lambda: img)["depth_mm"] is None
    res_tuple = ccs.capture_frame(lambda: (img, depth))
    assert res_tuple["depth_mm"].shape == (120, 160)
    assert ccs.capture_frame(lambda: {"bgr": img, "depth_mm": depth})["bgr"].shape == (120, 160, 3)

    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame(tmp_path / "does_not_exist.png")
    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_frame(lambda: np.zeros((0, 0, 3), dtype=np.uint8))


def test_capture_bundle_best_effort(tmp_path):
    good = tmp_path / "ok.png"
    cv2.imwrite(str(good), _make_bgr())
    specs = {"top": str(good), "missing": str(tmp_path / "nope.png")}

    with pytest.raises(ccs.CameraSourceError):
        ccs.capture_bundle(specs, best_effort=False)

    bundle = ccs.capture_bundle(specs, best_effort=True)
    assert bundle["top"]["ok"] is True and bundle["top"]["bgr"].shape == (120, 160, 3)
    assert bundle["missing"]["ok"] is False and "error" in bundle["missing"]


def test_source_cell_adapter_and_cell_wrist_observe(tmp_path):
    top_img = _make_bgr(h=480, w=640)
    wrist_img = _make_bgr(h=480, w=640)
    top_path = tmp_path / "top.png"
    cv2.imwrite(str(top_path), top_img)

    adapter = ccs.SourceCellAdapter({"top": str(top_path)})
    adapter.register("wrist", lambda: (wrist_img, np.full((480, 640), 220.0, np.float32)))
    assert adapter.roles() == ["top", "wrist"]
    assert adapter.depth_mm("wrist").shape == (480, 640)

    obs_top = cw.observe(adapter.frame("top"), mode="foreground")
    obs_wrist = cw.observe(adapter.frame("wrist"), mode="foreground")
    assert obs_top["found"] and obs_wrist["found"]
    assert abs(obs_wrist["cx"] - 320) < 2 and abs(obs_wrist["cy"] - 240) < 2
