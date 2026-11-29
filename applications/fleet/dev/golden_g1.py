#!/usr/bin/env python3
"""G1 golden path, stage 1 (virtual devices): one Fleet job -> Pinky carries to the cell stop -> OMX pick/place -> done.

    python applications/fleet/dev/golden_g1.py --out $ROSY_SCRATCH/golden-g1/run.json [--budget-s 20]

Starts the real Fleet app (simulation profile) beside VirtualCoreFleet (3 Pinky + 3 arm, virtual_core_fleet.py)
in this process and walks G1 only through the public Fleet HTTP an application uses (never a direct CORE call).
Each step S1..S7 is PASS, FAIL or GAP (the platform has no such path yet) with a reason and seconds.
Exit 1 on any FAIL; GAP alone exits 0 (a missing path is work to do, not a regression). LOCAL evidence only (D-91).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for _rel in ("tools/sim", "contracts/foundation", "operations/fleet", "operations/account", "operations/decision/src",
             "operations/world/src", "operations/site_execution/src",
             "contracts/learning/src", "contracts/skill/src", "contracts/motion/src", "middleware/core/services"):
    if str(ROOT / _rel) not in sys.path:
        sys.path.insert(0, str(ROOT / _rel))

PINKY = "rosy_45"
ARM = "arm_a"
#: The cell stop beside the arms (the S3 stop of virtual_core_fleet's world hook) and the south lane point
#: the 2026-11-24 closed loop drives to (>= 0.818 m from every arm, clear of the 0.45 m keep-out).
CELL_STOP = {"x": 0.745, "y": -0.207, "yaw": 0.0}
SOUTH_LANE = {"x": -0.1914, "y": -0.207, "yaw": -1.5708}
ARRIVE_M = 0.05
STEPS = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")


def _site_map(start: dict) -> dict:
    """START -> LANE -> S3 (stop) on free drive; the Pinky's start pose and the cell stop as places."""
    places = (("START", start["x"], start["y"], "start"), ("LANE", SOUTH_LANE["x"], SOUTH_LANE["y"], "junction"),
              ("S3", CELL_STOP["x"], CELL_STOP["y"], "stop"))
    edges = (("e1", "START", "LANE"), ("e2", "LANE", "S3"))
    xy = {p[0]: [p[1], p[2]] for p in places}
    return {"places": [{"id": p, "name": p, "x": x, "y": y, "kind": k,
                        **({"yaw": start["yaw"]} if k == "start" else {})} for p, x, y, k in places],
            "edges": [{"id": e, "from": a, "to": b, "polyline": [xy[a], xy[b]], "width_m": 0.2,
                       "speed_cap_mps": 0.2, "drive_mode": "free"} for e, a, b in edges]}


def _code(resp) -> str:
    try:
        detail = resp.json().get("detail")
    except ValueError:
        return f"HTTP {resp.status_code}"
    code = detail.get("code") if isinstance(detail, dict) else None
    inner = detail.get("detail") if isinstance(detail, dict) else None
    tail = f" {json.dumps(inner, default=str)[:200]}" if inner else ""
    return f"HTTP {resp.status_code} {code or json.dumps(detail)[:160]}{tail}"


def _poll(fn, budget_s: float, every_s: float = 0.2):
    deadline = time.monotonic() + budget_s
    while True:
        value = fn()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(every_s)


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


def walk(run: Run, work: Path, budget_s: float) -> None:
    from fastapi.testclient import TestClient
    from fleet.server.app import create_app
    from fleet.server.console import FleetConsole
    from fleet.server.mission_service import MissionService
    from fleet.server.mission_store import MissionStore
    from fleet.server.proposal_store import ProposalStore
    from fleet.server.task_service import FleetTaskService
    from fleet.server.task_store import FleetTaskStore
    from fleet.swarm.robots import load_robots
    from fleet.swarm.transport import HttpRobotClient
    from rosy_account.site_users import load_site_accounts
    import virtual_core_fleet as vcore

    t = time.monotonic()
    fleet = vcore.VirtualCoreFleet(host="127.0.0.1", base_port=0, token="virtual-core-g1-token")
    fleet.start()
    try:
        fleet.write_robots_yaml(work / "robots.yaml")
        endpoints = load_robots(work / "robots.yaml")
        console = FleetConsole(endpoints, [HttpRobotClient(ep) for ep in endpoints])
        db = work / "fleet.sqlite3"  # one journal for tasks, missions and proposals, as fleet.cli --tasks-db wires it
        tasks = FleetTaskService(FleetTaskStore(db), robot_ids=console.robot_ids)
        tokens = {"g1-operator": "g1-operator-token", "g1-approver": "g1-approver-token"}
        (work / "site-users.yaml").write_text("users:\n" + "".join(
            f"  - principal_id: {pid}\n    role: operator\n"
            f"    token_sha256: {hashlib.sha256(tok.encode()).hexdigest()}\n" for pid, tok in tokens.items()),
            encoding="utf-8")
        site_users, site_logins = load_site_accounts(work / "site-users.yaml")
        app = create_app(console, task_service=tasks, site_users=site_users, site_logins=site_logins,
                         mission_service=MissionService(MissionStore(db)), proposal_store=ProposalStore(db),
                         start_task_dispatcher=True, deployment_profile="simulation")
        op = {"Authorization": "Bearer " + tokens["g1-operator"]}
        with TestClient(app) as http:
            _walk(run, http, op, t, budget_s)
    finally:
        fleet.close()


def _walk(run: Run, http, op: dict, t: float, budget_s: float) -> None:
    get = lambda path, **kw: http.get(path, headers=op, **kw)  # noqa: E731
    def post(path, body=None, headers=None):
        return http.post(path, headers={**op, **(headers or {})}, json=body)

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
    run.record("S2", "PASS", "dispatch enabled", t)

    # S3 carry job: POST /api/fleet/trip-jobs to the cell stop, else the robots/{id}/goal fallback.
    t = time.monotonic()
    job, goal, why = None, None, []
    draft = http.put("/api/fleet/site-map/draft", headers=op, json={"map": _site_map(start)})
    if draft.status_code != 200:
        why.append("site-map draft " + _code(draft))
    else:
        act = post("/api/fleet/site-map/activate", {"expected_revision": draft.json().get("revision")})
        if act.status_code != 200:
            why.append("site-map activate " + _code(act))
    trip = post("/api/fleet/trip-jobs", {"robot_id": PINKY, "steps": [{"to": "S3"}]})
    if trip.status_code == 200:
        job = trip.json()["job"]
        run.record("S3", "PASS", "trip-job " + job["mission_id"], t, trip_job=job)
    else:
        why.append("trip-jobs " + _code(trip))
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
        run.record("S4", "FAIL", f"not at {target} within {budget_s:.0f} s (pose {pose})", t)
    elif target is CELL_STOP:
        run.record("S4", "PASS", "at the cell stop", t, pose=pose)
    else:
        run.record("S4", "GAP", "arrived at the south lane, not the cell stop", t, pose=pose)

    # S5 arm pick and place through Fleet (ARM transfer jobs); never the CORE arm endpoint directly.
    t = time.monotonic()
    profile = get("/api/fleet/execution-profile")
    run.facts["execution_profile"] = profile.json() if profile.status_code == 200 else _code(profile)
    probe = get("/api/fleet/arm-transfers/jobs", params={"request_key": "g1-probe"})
    if probe.status_code == 503 or probe.status_code == 404 and "NOT_FOUND" == probe.json().get("detail"):
        run.record("S5", "GAP", "arm-transfers " + _code(probe)
                   + ": no ARM transfer installation for the virtual arms (Fleet needs arm_transfer_installation"
                   + " and a capability reader; VirtualCoreFleet has no OMX local action socket)", t)
    else:
        run.record("S5", "GAP", "arm-transfers answered " + _code(probe)
                   + " but G1 has no transfer request for the virtual cell yet", t)

    # S6 completion and evidence read back from Fleet.
    t = time.monotonic()
    if job:
        row = get(f"/api/fleet/trip-jobs/{job['mission_id']}")
        ok = row.status_code == 200 and row.json()["job"]["status"] == "GOAL_CONFIRMED"
        run.record("S6", "PASS" if ok else "FAIL", "trip-job " + (row.json()["job"]["status"] if row.status_code == 200
                                                                  else _code(row)), t)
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
    run.record("S7", "PASS" if all_stopped else "FAIL",
               "estop on 6/6" if all_stopped else "estop not seen on every robot within 5 s", t)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="result JSON path")
    parser.add_argument("--budget-s", type=float, default=20.0, help="wait for the Pinky to arrive (S4)")
    args = parser.parse_args(argv)
    run, started = Run(), time.monotonic()
    with tempfile.TemporaryDirectory(prefix="golden-g1-", ignore_cleanup_errors=True) as work:
        try:
            walk(run, Path(work), args.budget_s)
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
