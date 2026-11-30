#!/usr/bin/env python3
"""G1 golden path, stage 1 (virtual devices): one Fleet job -> Pinky carries to the cell stop -> OMX pick/place -> done.

    python tools/sim/golden_g1.py --out $ROSY_SCRATCH/golden-g1/run.json [--budget-s 20]

An outside app: it imports only the standard library. It starts virtual_core_fleet.py (3 Pinky + 3 arm) and the real
Fleet (`python -m fleet.cli console`) as child processes, the source roots on the children's PYTHONPATH only, and
walks G1 through the public Fleet HTTP an application uses (never a direct CORE call). Child logs go beside --out.
Each step S1..S7 is PASS, FAIL or GAP (the platform has no such path yet) with a reason and seconds.
Exit 1 on any FAIL; GAP alone exits 0 (a missing path is work to do, not a regression). LOCAL evidence only (D-91).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Source roots the Fleet child imports from (its environment only; this script imports none of them).
CHILD_PATHS = ("tools/sim", "contracts/foundation", "operations/fleet", "operations/account", "operations/decision/src",
               "operations/world/src", "operations/site_execution/src", "contracts/learning/src",
               "contracts/skill/src", "contracts/motion/src", "middleware/core/services")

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


class Resp:
    """The two calls _walk reads from a reply: status_code and json()."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status_code, self._body = status, body

    def json(self):
        return json.loads(self._body.decode("utf-8") or "null")


class Http:
    def __init__(self, base: str, headers: dict) -> None:
        self.base, self.headers = base, headers

    def call(self, method: str, path: str, body=None, headers=None, params=None) -> Resp:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method, headers={
            **self.headers, **(headers or {}), **({"Content-Type": "application/json"} if data is not None else {})})
        try:
            with urllib.request.urlopen(req, timeout=10.0) as res:
                return Resp(res.status, res.read())
        except urllib.error.HTTPError as err:
            return Resp(err.code, err.read())

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def put(self, path, json=None, headers=None):  # noqa: A002 (the requests-style name _walk uses)
        return self.call("PUT", path, json, headers)


def _free_ports(count: int) -> int:
    """First port of `count` consecutive free loopback ports (virtual_core_fleet takes base..base+5)."""
    for _ in range(50):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            base = probe.getsockname()[1]
        if base + count > 65535:
            continue
        try:
            for port in range(base, base + count):
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))
            return base
        except OSError:
            continue
    raise RuntimeError(f"no {count} consecutive free ports")


def _healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2.0) as res:
            return res.status == 200
    except (OSError, ValueError):
        return False


def _tail(path: Path, n: int = 400) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-n:].replace("\n", " | ")
    except OSError:
        return ""


def walk(run: Run, work: Path, logs: Path, budget_s: float) -> None:
    t = time.monotonic()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(ROOT / rel) for rel in CHILD_PATHS] + [p for p in [os.environ.get("PYTHONPATH")] if p]),
        "ROSY_VIRTUAL_CORE_TOKEN": "virtual-core-g1-token", "PYTHONUNBUFFERED": "1"}
    env.pop("ROSY_DEPLOYMENT_PROFILE", None)  # Fleet's own default; G1 reports what that default opens
    tokens = {"g1-operator": "g1-operator-token", "g1-approver": "g1-approver-token"}
    (work / "site-users.yaml").write_text("users:\n" + "".join(
        f"  - principal_id: {pid}\n    role: operator\n"
        f"    token_sha256: {hashlib.sha256(tok.encode()).hexdigest()}\n" for pid, tok in tokens.items()),
        encoding="utf-8")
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
            # No --mission-api: it turns the task dispatcher off (fleet/cli.py), and the goal fallback needs it.
            children.append(subprocess.Popen(
                [sys.executable, "-m", "fleet.cli", "console", "--robots", str(work / "robots.yaml"),
                 "--users-file", str(work / "site-users.yaml"), "--host", "127.0.0.1", "--port", str(port),
                 "--tasks-db", str(work / "fleet.sqlite3")],
                cwd=str(work), env=env, stdout=fout, stderr=subprocess.STDOUT))
            fleet = f"http://127.0.0.1:{port}"
            if not _poll(lambda: children[-1].poll() is None and _healthy(fleet + "/healthz"), 90.0, 0.5):
                run.record("S1", "FAIL", f"Fleet did not come up (exit {children[-1].poll()}): " + _tail(flog), t)
                return
            _walk(run, Http(fleet, {"Authorization": "Bearer " + tokens["g1-operator"]}), t, budget_s)
    finally:
        for child in reversed(children):
            child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


def _walk(run: Run, http: Http, t: float, budget_s: float) -> None:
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
    run.record("S2", "PASS", "dispatch enabled", t)

    # S3 carry job: POST /api/fleet/trip-jobs to the cell stop, else the robots/{id}/goal fallback.
    t = time.monotonic()
    job, goal, why = None, None, []
    draft = http.put("/api/fleet/site-map/draft", json={"map": _site_map(start)})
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
        why.append("trip-jobs " + _code(trip) + (
            " (fleet.cli opens no simulation profile: ROSY_DEPLOYMENT_PROFILE takes device_trial|production, and"
            " trip-jobs POST also needs --mission-api, which turns the task dispatcher off)"
            if trip.status_code in (404, 405) else ""))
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
