"""Preflight gate and manifest tests for omx_policy_mix_manifest.py."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/sim"))
import omx_policy_mix_manifest as manifest_mod  # noqa: E402


def _make_dataset(
    base: Path,
    name: str,
    *,
    views=("top", "side", "a_wrist", "b_wrist"),
    fps: int = 15,
    robot_type: str = "omx_follower_pair",
    frames: int = 100,
    episodes: int = 4,
    goal_mode: str | None = "site",
    extra_features: dict | None = None,
) -> Path:
    ds_dir = base / name
    (ds_dir / "meta").mkdir(parents=True, exist_ok=True)
    features = {f"observation.images.{v}": {"dtype": "video", "shape": [240, 320, 3]} for v in views}
    features["observation.state"] = {"dtype": "float32", "shape": [12]}
    if extra_features:
        features.update(extra_features)
    info = {
        "fps": fps,
        "robot_type": robot_type,
        "total_frames": frames,
        "total_episodes": episodes,
        "features": features,
    }
    (ds_dir / "meta/info.json").write_text(json.dumps(info), encoding="utf-8")
    if goal_mode is not None:
        (base / f"{name}.steps.json").write_text(json.dumps({"goal_mode": goal_mode}), encoding="utf-8")
    return ds_dir


def _real(root, **kw) -> dict:
    """A real entry whose recorded camera names were checked to be the cell roles."""
    return {"root": root, "camera_map": {v: v for v in manifest_mod.TWO_ARM_VIEWS}, **kw}


def _record(*, preflight_ok: bool = True, generic_rigid: bool = False, object_id: str = "container", schema: str = manifest_mod.RECORD_SCHEMA) -> dict:
    return {
        "schema": schema,
        "sim_preflight_ok": preflight_ok,
        "generic_rigid": generic_rigid,
        "object_id": object_id,
    }


def test_happy_path_sim_plus_real_mix_manifest_and_counts(tmp_path):
    sim_ds = _make_dataset(tmp_path, "sim_part0", frames=600, episodes=20)
    real_ds = _make_dataset(tmp_path, "real_part0", frames=200, episodes=8)
    out_dir = tmp_path / "out"

    records = [
        _record(generic_rigid=True, object_id="box_a"),
        _record(generic_rigid=False, object_id="generic_rigid"),
        _record(generic_rigid=False, object_id="tray_b"),
    ]
    manifest = manifest_mod.build_mix_manifest(
        [{"root": sim_ds, "source_records": records[:2]}],
        [_real(real_ds, weight=2, randomized=True, source_records=records[2:])],
        skill="grasp",
        policy="act",
        feedback_report={"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": 0}},
        out_dir=out_dir,
    )

    assert manifest["schema"] == manifest_mod.SCHEMA
    assert manifest["ok"] is True
    assert manifest["reasons"] == []
    assert manifest["totals"] == {
        "frames": 1000,
        "episodes": 28,
        "sim_frames": 600,
        "real_frames": 400,
        "sim_share": 0.6,
        "real_share": 0.4,
        "unrandomized_share": 0.0,
        "generic_rigid_records": 2,
    }
    assert manifest["train_args"] == [
        "round",
        "--skill",
        "grasp",
        "--policy",
        "act",
        "--extra-dataset",
        str(real_ds),
        "--extra-dataset-weight",
        "2",
    ]
    written = json.loads((out_dir / "mix_manifest.json").read_text(encoding="utf-8"))
    assert written == manifest


def test_refuses_forbidden_legacy_cameras_and_missing_views(tmp_path):
    for bad_view in ("front", "rs", "overview"):
        sim_bad = _make_dataset(tmp_path, f"sim_{bad_view}", views=("top", "side", "wrist", bad_view))
        res = manifest_mod.build_mix_manifest([sim_bad])
        assert res["ok"] is False
        assert any(bad_view in r for r in res["reasons"])
        assert res["train_args"] == []

    no_top = _make_dataset(tmp_path, "no_top", views=("side", "wrist"))
    res_no_top = manifest_mod.build_mix_manifest([no_top])
    assert res_no_top["ok"] is False
    assert any("top" in r for r in res_no_top["reasons"])

    one_wrist = _make_dataset(tmp_path, "one_wrist", views=("top", "side", "a_wrist"))
    res_one_wrist = manifest_mod.build_mix_manifest([one_wrist])
    assert res_one_wrist["ok"] is False
    assert any("wrist" in r for r in res_one_wrist["reasons"])

    single_arm_ok = _make_dataset(tmp_path, "single_arm", views=manifest_mod.SINGLE_ARM_VIEWS)
    assert manifest_mod.build_mix_manifest([single_arm_ok])["ok"] is True


def test_refuses_feature_fps_and_goal_mode_mismatch(tmp_path):
    sim_ds = _make_dataset(tmp_path, "sim_base", fps=15, goal_mode="site")

    real_fps = _make_dataset(tmp_path, "real_fps", fps=30, goal_mode="site")
    res_fps = manifest_mod.build_mix_manifest([sim_ds], [_real(real_fps)])
    assert res_fps["ok"] is False
    assert any("fps" in r for r in res_fps["reasons"])

    real_feat = _make_dataset(tmp_path, "real_feat", extra_features={"observation.extra": {"dtype": "float32", "shape": [1]}})
    res_feat = manifest_mod.build_mix_manifest([sim_ds], [_real(real_feat)])
    assert res_feat["ok"] is False
    assert any("features differ" in r for r in res_feat["reasons"])

    real_mode = _make_dataset(tmp_path, "real_mode", goal_mode="joints")
    res_mode = manifest_mod.build_mix_manifest([sim_ds], [_real(real_mode)])
    assert res_mode["ok"] is False
    assert any("goal mode" in r for r in res_mode["reasons"])


def test_refuses_unrandomized_dominance(tmp_path):
    sim_ds = _make_dataset(tmp_path, "sim_rand", frames=700)
    real_fixed = _make_dataset(tmp_path, "real_fixed", frames=300)

    res = manifest_mod.build_mix_manifest(
        [sim_ds],
        [_real(real_fixed, weight=1, randomized=False)],
        max_unrandomized_share=0.25,
    )
    assert res["ok"] is False
    assert res["totals"]["unrandomized_share"] == 0.3
    assert any("unrandomized_share" in r for r in res["reasons"])
    assert res["train_args"] == []


def test_refuses_excessive_real_share_and_missing_sim_parts(tmp_path):
    sim_ds = _make_dataset(tmp_path, "sim_small", frames=200)
    real_ds = _make_dataset(tmp_path, "real_big", frames=800)

    res_real_heavy = manifest_mod.build_mix_manifest([sim_ds], [_real(real_ds)], max_real_share=0.70, min_sim_share=0.30)
    assert res_real_heavy["ok"] is False
    assert res_real_heavy["totals"]["real_share"] == 0.8
    assert res_real_heavy["totals"]["sim_share"] == 0.2
    assert any("real_share" in r for r in res_real_heavy["reasons"])
    assert any("sim_share" in r for r in res_real_heavy["reasons"])

    res_no_sim = manifest_mod.build_mix_manifest([], [_real(real_ds)])
    assert res_no_sim["ok"] is False
    assert any("at least one sim dataset" in r for r in res_no_sim["reasons"])


def test_refuses_blocked_feedback_report_and_unverified_source_records(tmp_path):
    sim_ds = _make_dataset(tmp_path, "sim_ok", frames=400)

    for bad_report in (
        {"camera_recal_required": True, "promote_allowed": True, "summary": {"false_green_count": 0}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": 1}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": float("nan")}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": float("-inf")}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": -1}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": True}},
        {"camera_recal_required": False, "promote_allowed": True, "summary": None},
        {"camera_recal_required": False, "promote_allowed": False, "summary": {"false_green_count": 0}},
    ):
        res = manifest_mod.build_mix_manifest([sim_ds], feedback_report=bad_report)
        assert res["ok"] is False
        assert res["train_args"] == []

    null_ds = tmp_path / "null_info_ds"
    (null_ds / "meta").mkdir(parents=True, exist_ok=True)
    (null_ds / "meta/info.json").write_text("null", encoding="utf-8")
    res_null = manifest_mod.build_mix_manifest([null_ds])
    assert res_null["ok"] is False
    assert any("JSON object" in r for r in res_null["reasons"])
    assert res_null["train_args"] == []

    bad_records = [_record(preflight_ok=False)]
    res_rec = manifest_mod.build_mix_manifest([{"root": sim_ds, "source_records": bad_records}])
    assert res_rec["ok"] is False
    assert any("sim_preflight_ok" in r for r in res_rec["reasons"])


def test_cli_main_exit_codes_and_output(tmp_path, capsys):
    sim_ds = _make_dataset(tmp_path, "sim_cli", frames=800, episodes=10)
    real_ds = _make_dataset(tmp_path, "real_cli", frames=200, episodes=5)
    out_ok = tmp_path / "cli_ok"
    fb_ok = tmp_path / "fb_ok.json"
    fb_ok.write_text(json.dumps({"camera_recal_required": False, "promote_allowed": True, "summary": {"false_green_count": 0}}), encoding="utf-8")

    rc_ok = manifest_mod.main(
        [
            "--sim",
            str(sim_ds),
            "--real",
            str(real_ds),
            "--real-weight",
            "1",
            "--real-camera-map",
            f"{real_ds}:top=top,side=side,a_wrist=a_wrist,b_wrist=b_wrist",
            "--skill",
            "release",
            "--policy",
            "smolvla",
            "--feedback-report",
            str(fb_ok),
            "--out-dir",
            str(out_ok),
        ]
    )
    assert rc_ok == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["ok"] is True
    assert out_json["train_args"][:5] == ["round", "--skill", "release", "--policy", "smolvla"]
    assert (out_ok / "mix_manifest.json").exists()

    out_bad = tmp_path / "cli_bad"
    rc_bad = manifest_mod.main(
        [
            "--sim",
            str(sim_ds),
            "--real",
            str(real_ds),
            "--real-weight",
            "1",
            "--real-weight",
            "2",
            "--out-dir",
            str(out_bad),
        ]
    )
    assert rc_bad == 2
    bad_json = json.loads(capsys.readouterr().out)
    assert bad_json["ok"] is False
    assert bad_json["train_args"] == []
    assert any("--real-weight count" in r for r in bad_json["reasons"])


def test_real_camera_names_are_not_roles_purple_sy(tmp_path):
    """Purple-SY: recorded rs = top D435, top = side camera (docs/solutions/logic-errors/omx-policy-camera-names-differ-from-cell-roles-2026-11-21.md)."""
    sim_ds = _make_dataset(tmp_path, "sim_ps", frames=600, views=manifest_mod.SINGLE_ARM_VIEWS)
    purple = _make_dataset(tmp_path, "purple", frames=200, views=("top", "wrist", "rs", "rs_depth"))
    build = lambda cmap: manifest_mod.build_mix_manifest([sim_ds], [{"root": purple, "camera_map": cmap}])  # noqa: E731

    # a name-only guess is not accepted: no map at all
    res_none = build(None)
    assert res_none["ok"] is False and any("needs camera_map" in r for r in res_none["reasons"])

    # explicit map classifies by role, and refuses until the dataset is converted
    res = build({"top": "side", "rs": "top", "wrist": "wrist", "rs_depth": "drop"})
    ds = res["datasets"][1]
    assert ds["roles"] == ["side", "top", "wrist"]
    assert res["ok"] is False and res["train_args"] == []
    assert any("must be renamed on disk" in r for r in res["reasons"])
    assert not any("forbidden" in r or "missing required" in r for r in res["reasons"])

    # bad maps: missing key, unknown role, two cameras one role
    for bad in (
        {"top": "side", "rs": "top", "wrist": "wrist"},
        {"top": "side", "rs": "overview", "wrist": "wrist", "rs_depth": "drop"},
        {"top": "top", "rs": "top", "wrist": "wrist", "rs_depth": "drop"},
    ):
        assert build(bad)["ok"] is False

    # identity map on a converted dataset passes
    conv = _make_dataset(tmp_path, "purple_conv", frames=200, views=manifest_mod.SINGLE_ARM_VIEWS)
    ok = manifest_mod.build_mix_manifest(
        [sim_ds], [{"root": conv, "camera_map": {v: v for v in manifest_mod.SINGLE_ARM_VIEWS}}]
    )
    assert ok["ok"] is True
