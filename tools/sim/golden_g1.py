#!/usr/bin/env python3
"""G1 golden path, stage 1 (virtual devices): one Fleet job -> Pinky carries to the cell stop -> OMX pick/place -> done.

    python tools/sim/golden_g1.py --out $ROSY_SCRATCH/golden-g1/run.json [--budget-s 20]

An outside app: it imports only the standard library (helpers: golden_g1_site.py). It starts virtual_core_fleet.py
(3 Pinky + 3 arm), on Linux the virtual cell owner golden_g1_arm.py, and the real Fleet (golden_g1_fleet.py, the
simulation profile) as child processes, the source roots on the children's PYTHONPATH only, and walks G1 through the
public Fleet HTTP an application uses (never a direct CORE call): a two-person trip proposal, the carry, Fleet's intake
proposal of the arm job, its admission, the receipt and the vehicle release. Without AF_UNIX/SO_PEERCRED (win32) there
is no cell owner and S5, S6 are GAP. Child logs go beside --out.
Each step S1..S7 is PASS, FAIL or GAP (the platform has no such path yet) with a reason and seconds.
Exit 1 on any FAIL; GAP alone exits 0 (a missing path is work to do, not a regression). LOCAL evidence only (D-91).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from golden_g1_site import (ARRIVE_M, CELL_STOP, CHILD_PATHS, OBSERVER_ENV, OBSERVER_TOKEN, PINKY, ROOT,  # noqa: E402
                            SOUTH_LANE, STEPS, Http, _camera, _code, _free_ports, _healthy, _poll, _site_map, _tail,
                            arm_supported, start_arm, write_site)

CARGO = "g1-cargo-1"  # the app's own cargo code: opaque to ROSY, carried into the arm job by Fleet's intake

class Run:
    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.facts: dict = {}

    def record(self, step: str, status: str, reason: str, started: float, **extra) -> None:
        assert status in ("PASS", "FAIL", "GAP"), status
        self.steps.append({"step": step, "status": status, "reason": reason,
                           "seconds": round(time.monotonic() - started, 3), **extra})

    def summary(self) -> str:
        return "G1 virtual: " + " ".join(
            s["step"] + " " + (s["status"] if s["status"] == "PASS" else f"{s['status']}({s['reason']})")
            for s in self.steps)


def _robot(state: dict, robot_id: str) -> dict:
    return next(r for r in state["robots"] if r["robot_id"] == robot_id)


def walk(run: Run, work: Path, logs: Path, budget_s: float) -> None:
    t = time.monotonic()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(ROOT / rel) for rel in CHILD_PATHS] + [p for p in [os.environ.get("PYTHONPATH")] if p]),
        "ROSY_VIRTUAL_CORE_TOKEN": "virtual-core-g1-token", "PYTHONUNBUFFERED": "1",
        "ROSY_G1_SIGHTING_TOKEN": "g1-virtual-camera-token", OBSERVER_ENV: OBSERVER_TOKEN}
    env.pop("ROSY_DEPLOYMENT_PROFILE", None)  # golden_g1_fleet.py sets the simulation profile itself
    tokens = write_site(work)
    base = _free_ports(6)
    children = []
    try:
        vlog, flog = logs.with_name(logs.name + "-vcore.log"), logs.with_name(logs.name + "-fleet.log")
        with vlog.open("w", encoding="utf-8") as vout, flog.open("w", encoding="utf-8") as fout:
            children.append(subprocess.Popen(
                [sys.executable, str(ROOT / "tools/sim/virtual_core_fleet.py"), "--host", "127.0.0.1",
                 "--base-port", str(base), "--token-env", "ROSY_VIRTUAL_CORE_TOKEN",
                 "--write-robots-yaml", str(work / "robots.yaml")],
                cwd=str(work), env=env, stdout=vout, stderr=subprocess.STDOUT))
            if not _poll(lambda: (work / "robots.yaml").exists() and all(
                    _healthy(f"http://127.0.0.1:{p}/healthz") for p in range(base, base + 6)), 30.0, 0.3):
                run.record("S1", "FAIL", "virtual CORE did not come up: " + _tail(vlog), t)
                return
            port = _free_ports(1)  # after the virtual CORE holds its six, so the two never share a port
            fleet = f"http://127.0.0.1:{port}"
            ctx = {"arm": None, "arm_why": arm_supported(), "arm_failed": False}
            if not ctx["arm_why"]:  # the arm starts first: Fleet reads the owner's capability at startup
                ctx["arm"], ctx["arm_why"] = start_arm(env, work, fleet, logs.with_name(logs.name + "-arm.log"), children,
                                                 tokens["g1-fence"])
                ctx["arm_failed"] = ctx["arm"] is None
            # simulation opens TRIP and ARM jobs; --mission-api gives them their ledger. The goal fallback
            # (robots/{id}/goal) then stays QUEUED: --mission-api turns the task dispatcher off (fleet/cli.py).
            fleet_env = {**env, "ROSY_VAR_LIB": str(work)}
            if ctx["arm"]:
                fleet_env["G1_ARM_READY"] = str(work / "arm-ready.json")
            children.append(subprocess.Popen(
                [sys.executable, str(ROOT / "tools/sim/golden_g1_fleet.py"), "console", "--robots", str(work / "robots.yaml"),
                 "--users-file", str(work / "site-users.yaml"), "--host", "127.0.0.1", "--port", str(port),
                 "--tasks-db", str(work / "fleet.sqlite3"), "--mission-api",
                 "--site-config", str(work / "site.yaml"),
                 "--sightings-config", str(work / "sightings.yaml")],
                cwd=str(work), env=fleet_env, stdout=fout, stderr=subprocess.STDOUT))
            if not _poll(lambda: children[-1].poll() is None and _healthy(fleet + "/healthz"), 90.0, 0.5):
                run.record("S1", "FAIL", f"Fleet did not come up (exit {children[-1].poll()}): " + _tail(flog), t)
                return
            seeing = threading.Event()
            threading.Thread(target=_camera, args=(f"http://127.0.0.1:{base + 1}", fleet, env, seeing),
                             daemon=True).start()
            try:
                header = lambda who: {"Authorization": "Bearer " + tokens[who]}  # noqa: E731
                ctx.update(approver=Http(fleet, header("g1-approver")), intake=Http(fleet, header("fleet-intake")))
                _walk(run, Http(fleet, header("g1-operator")), t, budget_s, ctx)
            finally:
                seeing.set()
    finally:
        for child in reversed(children):
            child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


ARM_JOBS = "/api/fleet/arm-transfers/jobs"
ARM_BUDGET_S = 120.0


def _arm_job(run: Run, ctx: dict, job: dict | None, get, generation: int, t: float) -> dict | None:
    """S5: find Fleet's intake proposal for the trip, admit it as the second person, wait for GOAL_CONFIRMED."""
    if ctx["arm"] is None:
        run.record("S5", "FAIL" if ctx["arm_failed"] else "GAP", ctx["arm_why"], t)
        return None
    if job is None:
        run.record("S5", "GAP", "no admitted trip job, so no intake proposal to admit", t)
        return None
    key, intake = "intake:" + job["mission_id"], ctx["intake"]
    found = _poll(lambda: (lambda r: r.status_code == 200 and r.json()["job"])(
        intake.get(ARM_JOBS, params={"request_key": key})), 30.0, 0.5)
    if not found:
        run.record("S5", "FAIL", f"no arm job {key} within 30 s: " + _code(intake.get(ARM_JOBS, params={"request_key": key})), t)
        return None
    admit = ctx["approver"].call("POST", f"{ARM_JOBS}/{found['mission_id']}/admit", {
        "expected_proposal_digest": found["proposal_digest"], "expected_generation": generation})
    if admit.status_code != 200:
        run.record("S5", "FAIL", "arm admit " + _code(admit), t)
        return None
    path = f"{ARM_JOBS}/{found['mission_id']}"
    row = _poll(lambda: (lambda r: r.status_code == 200 and r.json()["job"]["status"] in ("GOAL_CONFIRMED", "HOLD")
                         and r.json()["job"])(intake.get(path)), ARM_BUDGET_S, 1.0) or intake.get(path).json().get("job")
    receipt = intake.get(path + "/physical-receipt")
    if row and row["status"] == "GOAL_CONFIRMED" and receipt.status_code == 200:
        run.record("S5", "PASS", "arm job GOAL_CONFIRMED with physical receipt", t, arm_job=row)
        return row
    run.record("S5", "FAIL", f"arm job {row and row['status']} ({row and row.get('reason')}); receipt " + _code(receipt), t,
               arm_job=row, observation=_code(intake.get(path + "/physical-evidence")))
    return None


def _chain_problem(ctx: dict, job: dict, arm_job: dict, get) -> str:
    """S6: the arm job answers the trip, has evidence, and Fleet released the same Pinky; "" when all hold."""
    if arm_job["request_key"] != "intake:" + job["mission_id"]:
        return f"arm job request_key {arm_job['request_key']!r} does not name the trip"
    evidence = ctx["intake"].get(f"{ARM_JOBS}/{arm_job['mission_id']}/physical-evidence")
    if evidence.status_code != 200:
        return "physical-evidence " + _code(evidence)
    want = "s-done:" + arm_job["mission_id"]

    def released():
        page = ctx["intake"].get("/api/fleet/port-events", params={"limit": 200})
        return page.status_code == 200 and any(
            e["kind"] == "vehicle.release_permitted" and e["observation_ref"] == want and e["vehicle_id"] == PINKY
            for e in page.json()["events"])
    return "" if _poll(released, 15.0, 0.5) else f"no vehicle.release_permitted {want} for {PINKY} in port-events"


def _walk(run: Run, http: Http, t: float, budget_s: float, ctx: dict) -> None:
    get = http.get

    def post(path, body=None, headers=None):
        return http.call("POST", path, body, headers)

    # S1 Fleet up, all six robots online.
    state = _poll(lambda: (lambda r: r.status_code == 200 and r.json()["fleet"]["online"] == 6 and r.json())(
        get("/api/fleet/state")), 10.0)
    if not state:
        resp = get("/api/fleet/state")
        seen = _code(resp) if resp.status_code != 200 else resp.json()["fleet"]
        run.record("S1", "FAIL", f"not 6/6 online: {seen}", t)
        return
    run.record("S1", "PASS", "6/6 online", t, fleet=state["fleet"])
    start = dict(_robot(state, PINKY)["state"]["pose"])

    # S2 dispatch rearm (Fleet starts with dispatch closed).
    t = time.monotonic()
    ctrl = get("/api/fleet/dispatch-control")
    if ctrl.status_code != 200:
        run.record("S2", "FAIL", "dispatch-control " + _code(ctrl), t)
        return
    if not ctrl.json().get("dispatch_enabled"):
        rearm = post("/api/fleet/dispatch/rearm", {"expected_generation": ctrl.json()["generation"]})
        if rearm.status_code != 200 or rearm.json().get("dispatch_enabled") is not True:
            run.record("S2", "FAIL", "rearm " + _code(rearm), t)
            return
    generation = get("/api/fleet/dispatch-control").json()["generation"]  # the fence both admissions state
    run.record("S2", "PASS", "dispatch enabled", t)

    # S3 carry job: a trip proposal (g1-operator) admitted by a second person (g1-approver), else the goal fallback.
    t = time.monotonic()
    job, goal, why = None, None, []
    draft = http.put("/api/fleet/site-map/draft", json={"map": _site_map(start)})
    if draft.status_code != 200:
        why.append("site-map draft " + _code(draft))
    else:
        act = post("/api/fleet/site-map/activate", {"expected_revision": draft.json().get("revision")})
        if act.status_code != 200:
            why.append("site-map activate " + _code(act))
    # A job starts only on a trusted map pose: wait until the camera's sightings have anchored it.
    pose_ok = _poll(lambda: get(f"/api/fleet/robots/{PINKY}/map-pose").json().get("state") == "LOCALIZED", 10.0, 0.3)
    if not pose_ok:
        why.append("map pose not LOCALIZED: " + json.dumps(get(f"/api/fleet/robots/{PINKY}/map-pose").json())[:200])
    trip = post("/api/fleet/trip-proposals", {"request_key": "g1-carry-1", "candidate_robot_ids": [PINKY],
                                              "steps": [{"to": "S3"}], "object_ref": CARGO})
    if trip.status_code == 200:
        proposal = trip.json()["proposal"]
        trip = ctx["approver"].call("POST", f"/api/fleet/trip-proposals/{proposal['proposal_id']}/admit", {
            "expected_proposal_digest": proposal["proposal_digest"], "expected_generation": generation})
    if trip.status_code == 200:
        job = {"mission_id": trip.json()["proposal"]["mission_id"]}
        run.record("S3", "PASS", "trip proposal admitted by a second person: " + job["mission_id"], t, trip_job=job)
    else:
        why.append("trip-proposals " + _code(trip))
        target = CELL_STOP
        goal = post(f"/api/fleet/robots/{PINKY}/goal", target, {"Idempotency-Key": "g1-goal-cell"})
        if goal.status_code != 200:
            why.append("goal(cell stop) " + _code(goal))
            target = SOUTH_LANE  # not the cell: keeps S4 checking that Fleet still drives a Pinky at all
            goal = post(f"/api/fleet/robots/{PINKY}/goal", target, {"Idempotency-Key": "g1-goal-lane"})
            why.append("goal(south lane, not the cell) " + (_code(goal) if goal.status_code != 200 else "accepted"))
        else:
            why.append("goal(cell stop) accepted")
        if goal.status_code != 200:
            run.record("S3", "FAIL", "; ".join(why), t)
            return
        run.facts["goal_target"] = target
        run.record("S3", "GAP", "fallback robots/{id}/goal: " + "; ".join(why), t, goal=goal.json())

    # S4 arrival at the target, read from Fleet state (and the trip job when there is one).
    t = time.monotonic()
    target = CELL_STOP if job else run.facts["goal_target"]

    def arrived():
        pose = _robot(get("/api/fleet/state").json(), PINKY)["state"]["pose"]
        near = abs(pose["x"] - target["x"]) <= ARRIVE_M and abs(pose["y"] - target["y"]) <= ARRIVE_M
        if job:
            row = get(f"/api/fleet/trip-jobs/{job['mission_id']}").json().get("job", {})
            return near and row.get("status") == "GOAL_CONFIRMED" and row
        return near and pose
    seen = _poll(arrived, budget_s, 0.3)
    pose = _robot(get("/api/fleet/state").json(), PINKY)["state"]["pose"]
    if not seen:
        held = {}
        if job:  # why the job stopped: Fleet's trip records name the reason and the pose it saw
            held = {"trips": get("/api/fleet/trips").json()}
        run.record("S4", "FAIL", f"not at {target} within {budget_s:.0f} s (pose {pose})", t, held=held)
    elif target is CELL_STOP:
        run.record("S4", "PASS", "at the cell stop", t, pose=pose)
    else:
        run.record("S4", "GAP", "arrived at the south lane, not the cell stop", t, pose=pose)

    # S5 the arm job Fleet's intake proposed for the arrived trip: admitted by a second person, then the arm runs.
    t = time.monotonic()
    profile = get("/api/fleet/execution-profile")
    run.facts["execution_profile"] = profile.json() if profile.status_code == 200 else _code(profile)
    arm_job = _arm_job(run, ctx, job, get, generation, t)

    # S6 completion and evidence read back from Fleet.
    t = time.monotonic()
    if job:
        row = get(f"/api/fleet/trip-jobs/{job['mission_id']}")
        status = row.json()["job"]["status"] if row.status_code == 200 else _code(row)
        arm = next(s["status"] for s in run.steps if s["step"] == "S5")
        if status != "GOAL_CONFIRMED":
            run.record("S6", "FAIL", "trip-job " + status, t)
        elif arm != "PASS":  # G1 completes only when the carry and the arm work end in one job
            run.record("S6", "GAP", "carry trip-job GOAL_CONFIRMED; no arm step in the same job (S5 " + arm + ")", t)
        else:
            problem = _chain_problem(ctx, job, arm_job, get)
            run.record("S6", "FAIL" if problem else "PASS", problem or "Fleet-linked carry->arm chain: trip " + status
                       + ", arm job " + arm_job["mission_id"] + " (receipt, evidence, vehicle release)", t)
    else:
        task_id = ((goal.json() or {}).get("task") or {}).get("task_id") if goal is not None else None
        if task_id:
            def read():
                row = get(f"/api/fleet/tasks/{task_id}")
                return row, (row.json().get("task") or row.json()).get("status") if row.status_code == 200 else None
            _poll(lambda: read()[1] in ("SUCCEEDED", "FAILED", "CANCELED", "REJECTED"), 5.0, 0.5)
            row, status = read()
            run.record("S6", "GAP", f"only the navigate task record ({status or _code(row)}); no G1 job/evidence"
                       " ties carry and arm work together", t, task=row.json() if row.status_code == 200 else None)
        else:
            run.record("S6", "GAP", "goal reply carries no task id; no G1 job/evidence to read", t)

    # S7 Fleet E-stop reaches every robot (poll past SharedGather's 1 s cache).
    t = time.monotonic()
    stop = post("/api/fleet/estop")
    if stop.status_code != 200:
        run.record("S7", "FAIL", "estop " + _code(stop), t)
        return
    all_stopped = _poll(lambda: all(r["state"]["safety"]["estop"] is True
                                    for r in get("/api/fleet/state").json()["robots"]), 5.0, 0.25)
    local = (stop.json().get("omx_local_stop") or {}).get("state")
    if ctx["arm"] and local != "LOCAL_LATCHED":
        run.record("S7", "FAIL", f"omx_local_stop {local!r}, not LOCAL_LATCHED", t)
        return
    run.record("S7", "PASS" if all_stopped else "FAIL", ("estop on 6/6" if all_stopped else
               "estop not seen on every robot within 5 s") + (", arm LOCAL_LATCHED" if ctx["arm"] else ""), t)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="result JSON path")
    parser.add_argument("--budget-s", type=float, default=20.0, help="wait for the Pinky to arrive (S4)")
    args = parser.parse_args(argv)
    run, started = Run(), time.monotonic()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="golden-g1-", ignore_cleanup_errors=True) as work:
        try:
            walk(run, Path(work), args.out.with_suffix(""), args.budget_s)
        except Exception as exc:  # a crash is a FAIL of the step it interrupted, never a silent pass
            done = {s["step"] for s in run.steps}
            run.record(next((s for s in STEPS if s not in done), "S7"), "FAIL",
                       f"{type(exc).__name__}: {exc}"[:300], time.monotonic())
    status = "FAIL" if any(s["status"] == "FAIL" for s in run.steps) else (
        "GAP" if any(s["status"] == "GAP" for s in run.steps) else "PASS")
    result = {"schema": "rosy.golden-g1.v1", "stage": "virtual", "status": status,
              "seconds": round(time.monotonic() - started, 3), "steps": run.steps, "facts": run.facts,
              "summary": run.summary()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(result["summary"], flush=True)
    return 1 if status == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
