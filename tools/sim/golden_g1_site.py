"""G1 checker helpers: the site files, the ports, the HTTP client and the child processes of tools/sim/golden_g1.py.

Standard library only; the children import the platform from their own PYTHONPATH, never this process.
"""
from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import threading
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
#: Fleet stops a robot's front at a stop place's line, centre front + margin before it (fleet routing/stop_line.py:
#: 0.04205 + 0.01 m for a Pinky), so S3's line sits that far past CELL_STOP along the +x approach.
STOP_LINE_M = 0.05205
#: Fleet counts a free robot within 0.15 m of a segment end as on the next segment (trip_ports advance_free_m) and
#: measures its lane offset there, so a corridor narrower than 2 x 0.15 m flags a robot rounding the corner off-lane.
FREE_WIDTH_M = 0.4
MAP_ID = "site_map_v2"  # virtual_core_fleet's map frame; the site map and the virtual camera use it too
CAMERA_CAL, CAMERA_CORNERS = "g1-virtual-cal", (30, 31, 32, 33)
STEPS = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")


def _site_map(start: dict) -> dict:
    """START -> LANE -> S3 (stop) on free drive; the Pinky's start pose and the cell stop as places."""
    places = (("START", start["x"], start["y"], "start"), ("LANE", SOUTH_LANE["x"], SOUTH_LANE["y"], "junction"),
              ("S3", CELL_STOP["x"] + STOP_LINE_M, CELL_STOP["y"], "stop"))
    edges = (("e1", "START", "LANE"), ("e2", "LANE", "S3"))
    xy = {p[0]: [p[1], p[2]] for p in places}
    return {"map_id": MAP_ID, "places": [{"id": p, "name": p, "x": x, "y": y, "kind": k,
                        **({"yaw": start["yaw"]} if k == "start" else {})} for p, x, y, k in places],
            "edges": [{"id": e, "from": a, "to": b, "polyline": [xy[a], xy[b]], "width_m": FREE_WIDTH_M,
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


def _camera(core: str, fleet: str, env: dict, stop: threading.Event) -> None:
    """A virtual ceiling camera at 5 Hz: the Pinky's true pose (virtual CORE) as a Rosy Cam sighting."""
    robot = Http(core, {"Authorization": "Bearer " + env["ROSY_VIRTUAL_CORE_TOKEN"]})
    cam = Http(fleet, {"Authorization": "Bearer " + env["ROSY_G1_SIGHTING_TOKEN"]})
    seq = 0
    while not stop.wait(0.2):
        try:
            pose = robot.get("/api/v1/robot/state").json()["pose"]
            cam.call("POST", "/api/fleet/sightings", {
                "robot_id": PINKY, "x": pose["x"], "y": pose["y"], "yaw": pose["yaw"], "captured_at": time.time(),
                "seq": seq, "map_id": MAP_ID, "calibration_revision": CAMERA_CAL, "processor_revision": "g1-virtual",
                "quality": 1.0, "corner_marker_ids": list(CAMERA_CORNERS)})
            seq += 1
        except (OSError, ValueError, KeyError):
            continue  # a missed frame is a missed frame; Fleet's map pose ages it out


#: principal -> (token, role). fleet-intake is Fleet's own intake proposer name (it reads the job it proposed).
USERS = {"g1-operator": ("g1-operator-token", "operator"), "g1-approver": ("g1-approver-token", "operator"),
         "fleet-intake": ("g1-intake-token", "viewer"),
         "g1-fence": ("g1-fence-token", "viewer")}  # g1-fence: the arm owner reads dispatch-control with it
OBSERVER_ENV, OBSERVER_TOKEN = "G1_OBSERVER_TOKEN", "g1-observer-token-0123456789-abcdef"  # 35 chars, not a site user
SOCKET_ROOT_MAX = 50  # control.sock under it must fit AF_UNIX's 107 bytes with a long instance id


def write_site(work: Path) -> dict:
    """Loopback temp site files; returns each principal's bearer token."""
    # D-760 job admission: Fleet holds each trip robot's CORE lease and the traffic authority is on.
    (work / "site.yaml").write_text("fleet:\n  trip_lease_required: true\n  trip_lease_ttl_s: 8.0\n"
                                    "  traffic:\n    authority: true\n", encoding="utf-8")
    # The virtual ceiling camera: the site's Rosy Cam sightings anchor Fleet's trip map pose (D-494 3).
    (work / "sightings.yaml").write_text(
        f"sources:\n  - source_id: g1_virtual_ceiling\n    token_env: ROSY_G1_SIGHTING_TOKEN\n"
        f"    robot_ids: [{PINKY}]\n    map_id: {MAP_ID}\n    calibration_revision: {CAMERA_CAL}\n"
        f"    corner_marker_ids: {list(CAMERA_CORNERS)}\n", encoding="utf-8")
    (work / "site-users.yaml").write_text("users:\n" + "".join(
        f"  - principal_id: {pid}\n    role: {role}\n    token_sha256: {hashlib.sha256(tok.encode()).hexdigest()}\n"
        for pid, (tok, role) in USERS.items()), encoding="utf-8")
    return {pid: tok for pid, (tok, _) in USERS.items()}


def arm_supported() -> str:
    """"" when the cell owner can run here, else the reason (it needs AF_UNIX and SO_PEERCRED: Linux)."""
    if sys.platform.startswith("linux") and hasattr(socket, "AF_UNIX") and hasattr(socket, "SO_PEERCRED"):
        return ""
    return f"no AF_UNIX/SO_PEERCRED on {sys.platform}: arm owner runs on Linux CI"


def start_arm(env: dict, work: Path, fleet_url: str, log: Path, children: list, fence_token: str) -> tuple[dict | None, str]:
    """Start the virtual arm child and wait for its ready file; (ready, "") or (None, why it is not there)."""
    root = tempfile.mkdtemp(prefix="g1-", dir="/tmp")  # short: AF_UNIX paths stop at 107 bytes
    if len(root) > SOCKET_ROOT_MAX:
        return None, f"socket root {root} is longer than {SOCKET_ROOT_MAX} bytes"
    ready_file = work / "arm-ready.json"
    with log.open("w", encoding="utf-8") as out:
        children.append(subprocess.Popen(
            [sys.executable, str(ROOT / "tools/sim/golden_g1_arm.py"), "--work", str(work / "arm"), "--socket-root", root,
             "--fleet", fleet_url, "--observer-token-env", OBSERVER_ENV, "--ready-file", str(ready_file)],
            cwd=str(work), env={**env, "ROSY_FLEET_FENCE_TOKEN": fence_token}, stdout=out, stderr=subprocess.STDOUT))
    arm = children[-1]
    if not _poll(lambda: ready_file.exists() or arm.poll() is not None, 60.0, 0.3) or not ready_file.exists():
        return None, f"arm child not ready (exit {arm.poll()}): " + _tail(log)
    return json.loads(ready_file.read_text(encoding="utf-8")), ""
