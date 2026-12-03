"""Track B stage chain (drift -> object model -> candidates -> sim_verify job -> attempt record), all fakes: no hardware, no simulator."""
import json
from pathlib import Path
import sys

import pytest

np = pytest.importorskip("numpy")

ROOT = Path(__file__).resolve().parents[1]
for sub in ("tools/sim", "deploy/robot/omx", "test"):
    sys.path.insert(0, str(ROOT / sub))

import cell_attempt_record as rec_mod  # noqa: E402
import cell_free_source as cfs  # noqa: E402
import cell_pick_geom as geom  # noqa: E402
import omx_generic_grasp_loop as loop  # noqa: E402
import omx_loop  # noqa: E402
import omx_policy_mix_manifest as mix  # noqa: E402
from test_omx_cell_grasp_candidates import model  # noqa: E402
from test_omx_policy_mix_manifest import _make_dataset, _real  # noqa: E402

SHA = "b" * 40
FRAME = np.full((8, 8, 3), 7, np.uint8)


def fake_prepare(object_model):
    def prepare(adapter, cfg, calibration, anchor, roi, catalog, out):
        out["free_source"] = {"object": "generic_rigid", "object_model": object_model, "ad_hoc_object": {"id": "generic_rigid"}}
        return cfg, calibration, roi, None
    return prepare


def run(monkeypatch, tmp_path, object_model, **kw):
    monkeypatch.setattr(cfs, "prepare", fake_prepare(object_model))
    args = dict(config={"sites": {"plate": {"yaw_deg": 0.0}}}, calibration={}, anchor="plate", roi=None, catalog=[], out_dir=tmp_path,
                run_preflight=False, code_sha=SHA, reach_fn=lambda *a: True)
    return loop.run_plan_and_preflight({"top": lambda: FRAME}, **{**args, **kw})


@pytest.mark.parametrize("offset", [90.0, 60.0, -30.0])
@pytest.mark.parametrize("long_axis", [0, 25, 70, -50])
def test_candidate_yaw_matches_plan_pick_grasp_yaw_on_a_box(offset, long_axis):
    seen = []
    out = loop.candidates_for_arm(model(yaw=float(long_axis)), {"closing_axis_offset_deg": offset, "sites": {"s": {"yaw_deg": 10.0}}}, "s",
                                  lambda x, y, z, yaw: seen.append(yaw) or True)
    across = next(c for c in out["candidates"] if c["width_mm"] == 30.0)  # jaws close across the 60 mm long axis
    want = geom.grasp_yaw({"sites": {"s": {"yaw_deg": 10.0}}}, "s", {"long_axis_deg": float(long_axis)}, {"grasp": {"jaw_axis_deg_from_long": 90}}, offset)
    assert across["yaw_deg"] == pytest.approx(want, abs=0.11) and across["yaw_deg"] in seen and out["offset_assumed"] is False


def test_happy_path_writes_proposal_job_and_attempt_record(monkeypatch, tmp_path):
    res = run(monkeypatch, tmp_path, model())
    assert res["ok"] is True and res["stage"] == "awaiting_verify" and res["policy_dataset_record"]["sim_preflight_ok"] is False
    job = omx_loop.read_job(tmp_path / "verify_job.json")  # validated on read
    assert job["kind"] == "sim_verify" and job["state"] == "waiting_for_host" and job["inputs"][0]["digest"] == omx_loop.digest(tmp_path / "grasp_candidates.json")
    r = json.loads((tmp_path / "attempt_record.json").read_text(encoding="utf-8"))
    assert rec_mod.validate(r) == [] and r["allow_direct_actuation"] is False and r["verify"]["state"] == "waiting_for_host"
    assert r["chosen"] == res["chosen_candidate"] and (tmp_path / "proposal.json").is_file() and (tmp_path / "object_model.json").is_file()


def test_no_verify_job_from_uncommitted_code(monkeypatch, tmp_path):
    run(monkeypatch, tmp_path, model(), code_sha=SHA + "+dirty")
    assert not (tmp_path / "verify_job.json").exists()  # a host would check out SHA, not the code that made the candidates


def test_job_is_queued_only_when_a_host_has_every_capability(monkeypatch, tmp_path):
    res = run(monkeypatch, tmp_path, model(), caps_by_host={"g@1": {"mujoco_egl", "nvidia_gpu"}, "a@2": {"mujoco_egl"}})
    assert res["verify_job"]["state"] == "queued" and res["attempt_record"]["verify"]["hosts"] == ["g@1"]


def test_refuses_model_issues_and_missing_model(monkeypatch, tmp_path):
    for bad in (model(issues=["too_few_points"]), None):
        res = run(monkeypatch, tmp_path, bad)
        assert res["ok"] is False and res["stage"] == "object_model"
    assert not (tmp_path / "verify_job.json").exists()


def test_refuses_when_no_candidate_is_left(monkeypatch, tmp_path):
    for kw in ({"object_model": model(size=(120.0, 90.0, 30.0))}, {"object_model": model(), "reach_fn": lambda *a: False}):
        res = run(monkeypatch, tmp_path, **kw)
        assert res["ok"] is False and res["stage"] == "grasp_candidates" and not (tmp_path / "attempt_record.json").exists()


def test_attempt_record_accepted_as_mix_source_record(monkeypatch, tmp_path):
    verified = run(monkeypatch, tmp_path, model())["attempt_record"]
    done = dict(verified, verify=dict(verified["verify"], state="done"))
    done = rec_mod.attach_execution(done, {"attempt_id": "x1", "outcome": "ok"}, episode_ref="ep/3")
    assert rec_mod.validate(done) == [] and done["execution"]["outcome"] == "ok" and done["dataset"] == {"episode_ref": "ep/3"}
    ds = _make_dataset(tmp_path, "real0")
    ok = mix.build_mix_manifest([_real(ds, source_records=[done])])
    assert ok["ok"] is True and ok["totals"]["generic_rigid_records"] == 1
    waiting = mix.build_mix_manifest([_real(ds, source_records=[verified])])  # job still waiting: not verified, fail closed
    assert waiting["ok"] is False and any("sim_preflight_ok" in r for r in waiting["reasons"])
    broken = mix.build_mix_manifest([_real(ds, source_records=[dict(done, allow_direct_actuation=True)])])
    assert broken["ok"] is False and any("allow_direct_actuation" in r for r in broken["reasons"])
