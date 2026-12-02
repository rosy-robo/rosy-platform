#!/usr/bin/env python3
"""Serve the Golden G1 virtual OMX owner and its independent observer."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from omx_adapter.command_owner import TrajectoryCommand
    from omx_adapter.ros_goal_contract import RosGoalEvent

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "deploy/robot/omx/sim/cell_profile.yaml"

# PYTHONPATH uses these repo-relative roots so the arm can also run from a source checkout.
SOURCE_PATHS = (
    "contracts/foundation", "contracts/skill/src", "contracts/motion/src", "contracts/learning/src",
    "middleware/devices/omx/adapter", "middleware/devices/omx/agent/src",
    "middleware/skills/api/src", "middleware/skills/manipulation/src", "integrations/robots/omx/src",
    "operations/processes/palletizing/src", "operations/site_execution/src", "operations/world/src",
    "operations/fleet",
)
FENCE_TOKEN_ENV = "ROSY_FLEET_FENCE_TOKEN"
MOTION_TIME_SCALE = 0.1


@dataclass
class Goal:
    command: TrajectoryCommand
    started: float
    start_positions: tuple[float, ...]
    goal_id: str = field(default_factory=lambda: str(uuid4()))
    callback: Callable[[RosGoalEvent], bool] | None = None
    status: int | None = None
    next_point: int = 0

    def __post_init__(self):
        self.times = tuple(point.time_from_start_s for point in self.command.trajectory_points)

    def done(self):
        return self.status is not None

    def succeeded(self):
        return self.status == 4

    def cancel(self):
        self.status = 5

    def advance(self, now, move):
        points, names = self.command.trajectory_points, self.command.joint_names
        elapsed = (now - self.started) / MOTION_TIME_SCALE
        end = bisect_right(self.times, elapsed, lo=self.next_point)
        # Visit crossed waypoints so a delayed tick still observes contact and release.
        for point in points[self.next_point:end]:
            move(dict(zip(names, point.positions)))
        self.next_point = end
        if end == len(points):
            self.status = 4
            return
        left_t, left = (self.times[end - 1], points[end - 1].positions) if end else (0.0, self.start_positions)
        ratio = (elapsed - left_t) / (self.times[end] - left_t)
        move({name: a + (b - a) * ratio for name, a, b in zip(names, left, points[end].positions)})


class Cargo:
    def __init__(self, writer, scene, contact):
        from omx_cell_world import quaternion

        self.writer, self.contact = writer, contact
        w, x, y, z = quaternion(scene["rpy"])
        self.position, self.orientation = tuple(scene["pos"]), (x, y, z, w)
        self.attachment = None

    def move(self, positions):
        from transfer_installation import _qmul
        from transfer_observer import _apply
        from transfer_state_writer import GRIPPER_JOINT, HELD_RADIUS_M

        q = positions[GRIPPER_JOINT]
        if self.attachment is None:
            if q > self.contact or math.dist(self.writer.jaw_midpoint(positions), self.position) > HELD_RADIUS_M:
                return
        rotation, tcp = self.writer.model.frames(positions, self.writer.base)["end_effector_link"]
        yaw = math.atan2(rotation[1][2], rotation[0][2])
        if self.attachment is None:
            difference = tuple(p - t for p, t in zip(self.position, tcp))
            self.attachment = (_apply(tuple(zip(*rotation)), difference), yaw, self.orientation)
        offset, grasp_yaw, orientation = self.attachment
        self.position = tuple(t + d for t, d in zip(tcp, _apply(rotation, offset)))
        # shortcut: G1 keeps the box upright, use full attitude for tilted grasps.
        half_yaw = (yaw - grasp_yaw) / 2
        self.orientation = _qmul((0.0, 0.0, math.sin(half_yaw), math.cos(half_yaw)), orientation)
        if q > self.contact:
            self.attachment = None


class SimRuntime:
    monotonic = staticmethod(time.monotonic)

    def __init__(self, config, writer, home, scene, profile):
        from omx_adapter.command_owner import ArmCommandOwner

        self.owner = ArmCommandOwner(config, self, monotonic=self.monotonic)
        self.writer, self.profile = writer, profile
        self.cargo = Cargo(writer, scene, profile.gripper_contact_for_width(min(scene["size"][:2])))
        self.positions, self.updated_at = home, self.monotonic()
        self.goal = None
        self.latest_joint_state = None
        self.tick()

    @property
    def command_owner(self):
        return self.owner

    def send_goal(self, command):
        start = tuple(self.positions[name] for name in command.joint_names)
        self.goal = Goal(command, self.monotonic(), start)
        return self.goal

    def submit(self, command, *, on_goal_event):
        from omx_adapter.pick_place.pick_place_runner import PhaseDispatch

        with self.owner.command_transaction():
            decision = self.owner.submit(command)
            if decision.accepted and decision.reason == "submitted":
                self.goal.callback = on_goal_event
                self._event(self.goal, "GOAL_ACCEPTED", 1)
                return PhaseDispatch(dispatched=True)
            return PhaseDispatch(dispatched=None if decision.reason == "action_submission_failed" else False)

    def cancel_goal(self, goal_id):
        with self.owner.command_transaction():
            if self.goal is None or self.goal.goal_id != goal_id or self.goal.done():
                return None
            command = self.goal.command
            return self.owner.cancel(command_id=command.command_id, owner=command.owner).reason == "cancel_requested"

    def _event(self, goal, kind, sequence, **result):
        from omx_adapter.ros_goal_contract import RosGoalEvent

        command = goal.command
        if not goal.callback(RosGoalEvent(kind=kind, command_id=command.command_id, phase_id=command.phase_id,
                                          goal_id=goal.goal_id, observed_at_monotonic_s=self.monotonic(),
                                          sequence=sequence, **result)):
            raise RuntimeError("the owner refused its simulated goal event")

    def _move(self, positions):
        if positions != self.positions:
            self.cargo.move(positions)
            self.positions = positions

    def tick(self):
        from omx_adapter.command_owner import JointStateSnapshot

        with self.owner.command_transaction():
            now, previous, goal = self.monotonic(), self.positions, self.goal
            if goal is not None and not goal.done():
                goal.advance(now, self._move)
            elapsed = now - self.updated_at
            rates = [(self.positions[name] - previous[name]) / elapsed if elapsed else 0.0 for name in self.positions]
            self.updated_at = now
            state = JointStateSnapshot(self.positions, self.writer.sequence + 1, now,
                                       self.owner.config.calibration_revision)
            self.owner.observe_joint_state(state)
            self.latest_joint_state = self.owner.joint_state
            decision = self.owner.poll()
            if goal is not None and goal.done():
                self.goal = None
                if goal.succeeded() and decision.reason != "completed":
                    goal.status = 6
            else:
                goal = None
            position, orientation = self.cargo.position, self.cargo.orientation
        self.writer.objects([(self.writer.object_name, position, orientation)])
        self.writer.joints(self.positions, self.positions.values(), rates)
        if goal is not None and goal.callback is not None:
            self._event(goal, "TERMINAL_RESULT", 2, status=goal.status, result_code=0 if goal.succeeded() else 1)

    def gripper(self, grant):
        from omx_adapter.gripper_contract import GripperObservation
        from rosy_agent.omx_cell_owner import GRIPPER_SENSOR_REVISION

        with self.owner.command_transaction():
            state = self.latest_joint_state
            q = state.positions[self.profile.gripper_joint]
            held = self.cargo.attachment is not None
            opened = abs(q - self.profile.gripper_open) <= self.profile.start_state_tolerance_rad
            status = "OPEN" if opened else "CLOSED" if q <= self.cargo.contact else "UNKNOWN"
            return GripperObservation(grant.workcell_id, grant.instance_id, GRIPPER_SENSOR_REVISION,
                                      state.sequence, state.received_at, status, held,
                                      self.writer.object_ref if held else None, grant.dispatch_generation)


def write_json(path, document):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(document), encoding="utf-8")
    temporary.replace(path)


def run(args, stopped, locks):
    import fcntl

    from omx_adapter.pose_plan import CellPlanningProfile
    from omx_cell_world import boxes
    from rosy.processes.palletizing.acceptance import CellDocumentRules
    from rosy_agent.fleet_fence import HttpFleetFenceReadback
    from rosy_agent.omx_cell_owner import CellOwnerSettings, build_cell_owner
    from transfer_installation import ASSETS, document, load, owner_installation
    from transfer_observer import ArmModel, Client
    from transfer_state_writer import Writer

    token = os.environ.get(args.observer_token_env, "")
    fence_token = os.environ.get(FENCE_TOKEN_ENV, "")
    client = Client(args.fleet, token)
    if token == fence_token:
        raise ValueError("the observer and Fleet viewer require separate credentials")
    fence = None
    if fence_token:
        fence = HttpFleetFenceReadback(client.origin + "/api/fleet/dispatch-control", fence_token)
    else:
        print(f"Fleet rearm and dispatch require {FENCE_TOKEN_ENV}", file=sys.stderr, flush=True)
    spec = load()
    instance_id, workcell_id = spec["instance_id"], spec["workcell_id"]
    socket_directory = args.socket_root / instance_id
    if len(os.fsencode(socket_directory / "control.sock")) > 107:
        raise ValueError("arm control socket path exceeds 107 bytes")
    args.work.mkdir(parents=True, exist_ok=True)
    args.ready_file.parent.mkdir(parents=True, exist_ok=True)
    socket_directory.mkdir(parents=True, exist_ok=True)
    # Keep another arm child from replacing live state files or racing the socket bind.
    for directory in dict.fromkeys((args.work, socket_directory)):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        locks.callback(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.ready_file.exists():
        raise FileExistsError("arm ready file already exists")
    if (socket_directory / "control.sock").exists():
        raise FileExistsError("arm control socket already exists")

    written = document(spec)
    installation = args.work / "installation.json"
    bases = installation.with_suffix(".bases.json")
    write_json(installation, written)
    write_json(bases, written["bases"])
    model = ArmModel.load(ASSETS)
    scene = next(box for box in boxes() if box["name"] == written["object"]["body"] and not box["static"])
    writer = Writer(model, written["bases"][instance_id], instance_id, scene["name"],
                    written["object"]["ref"], args.work / "arm-state.json")
    settings = CellOwnerSettings(workcell_id, instance_id, args.work / "arm.sqlite3", args.socket_root,
                                 os.getuid(), PROFILE, spec["calibration_revision"], spec["transform_revision"], 0.001)
    profile = CellPlanningProfile.load(PROFILE)
    owner = build_cell_owner(
        settings, runtime_factory=lambda config: SimRuntime(config, writer, written["home_joints"], scene, profile),
        goal_port_factory=lambda runtime: runtime, http_app_factory=lambda runtime: None,
        refuse_second_owner=lambda: None, gripper_readback=lambda grant: owner.runtime.gripper(grant),
        fleet_fence_current=lambda epoch, generation: fence is not None and fence(epoch, generation),
        document_rules=CellDocumentRules,
        arm_transfer=owner_installation(spec, written["policy_digest"]),
    )
    server = owner.uds_server
    thread = threading.Thread(target=server.serve_forever, name="arm-owner-uds")
    thread.start()
    observer = None
    published = False
    try:
        deadline = time.monotonic() + 5
        while not server.is_serving:
            if stopped():
                return 0
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("arm control socket did not start")
            time.sleep(0.01)
        if stopped():
            return 0
        observer_env = {key: value for key, value in os.environ.items() if key not in
                        {FENCE_TOKEN_ENV, args.observer_token_env}}
        observer_env["ROSY_TRANSFER_OBSERVER_TOKEN"] = token
        observer = subprocess.Popen(
            [sys.executable, "-u", str(Path(__file__).with_name("transfer_observer.py")),
             "--origin", client.origin, "--assets", str(ASSETS), "--bases", str(bases),
             "--state", str(writer.path), "run"], env=observer_env, stdin=subprocess.DEVNULL,
        )
        write_json(args.ready_file, {"instance_id": instance_id, "workcell_id": workcell_id,
                                     "installation": str(installation), "intake_point": scene["name"],
                                     "socket_root": str(args.socket_root)})
        published = True
        while not stopped():
            if not server.is_serving or observer.poll() is not None:
                raise RuntimeError("arm owner or observer stopped unexpectedly")
            owner.runtime.tick()
            owner.advance_pending()
            time.sleep(0.02)
        return 0
    finally:
        server.stop()
        if observer is not None:
            observer.terminate()
            try:
                observer.wait(timeout=2)
            except subprocess.TimeoutExpired:
                observer.kill()
                observer.wait()
        thread.join()
        if published:
            args.ready_file.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"Set {FENCE_TOKEN_ENV} to a separate Fleet viewer token for dispatch-control.\n"
        "Source checkout PYTHONPATH roots (added automatically when missing):\n  " + "\n  ".join(SOURCE_PATHS),
    )
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--socket-root", required=True, type=Path)
    parser.add_argument("--fleet", required=True, help="Fleet HTTP origin on a literal loopback IP")
    parser.add_argument("--observer-token-env", required=True)
    parser.add_argument("--ready-file", required=True, type=Path)
    if not all(hasattr(socket, name) for name in ("AF_UNIX", "SO_PEERCRED")):
        if (sys.argv[1:] if argv is None else argv) not in (["--help"], ["-h"]):
            parser.exit(3, f"Golden G1 arm requires AF_UNIX and SO_PEERCRED on {sys.platform}\n")
    args = parser.parse_args(argv)
    args.work, args.socket_root, args.ready_file = (path.resolve() for path in
                                                  (args.work, args.socket_root, args.ready_file))
    for root in SOURCE_PATHS:
        path = str(ROOT / root)
        if path not in sys.path:
            sys.path.append(path)
    interrupted = False

    def request_stop(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, request_stop)
    try:
        with ExitStack() as locks:
            return run(args, lambda: interrupted, locks)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(2, f"Golden G1 arm: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
