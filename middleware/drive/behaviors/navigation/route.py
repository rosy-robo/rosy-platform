"""NAV-008 route drive (D-1009): one request, ordered points, each `pass` or `stop`. ROS-free.

A route is cut at its `stop` points. Each cut is one Nav2 action (NavigateThroughPoses when the leg has
pass points, NavigateToPose when it has none): the robot drives through the pass points without
stopping and halts only at the stop that ends the leg. The whole route is ONE native run, one
correlation id and one lease, so Fleet sends it once and never meets 409 NAVIGATION_ACTIVE between points.

Skip rules (pass points only; a stop point is never skipped):
  1. a pass point inside a lethal/inscribed/unknown/off-grid global-costmap cell is dropped before the leg is sent;
  2. a leg that fails with pass points still ahead is resent without the first of them.
A route fails when a leg without pass points fails, or when NAV-006 (no progress) cancels it.
Functions are bound onto `NavigationManager` (manager.py is at its size limit).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional
from uuid import UUID

PASS, STOP = "pass", "stop"
MAX_POINTS = 64
#: costmap values from here up are inscribed (253), lethal (254) or unknown (255).
BLOCKED_COST = 253
#: a pass point this close to the pose counts as passed. Display and skip bookkeeping only; Nav2's BT
#: removes passed points from its own list.
PASSED_RADIUS_M = 0.12


@dataclass
class RoutePoint:
    x: float
    y: float
    kind: str = STOP
    yaw: Optional[float] = None
    state: str = "pending"  # pending | reached | skipped | stopped


@dataclass
class RouteRun:
    points: list[RoutePoint]
    run_id: Optional[UUID] = None
    leg_first: int = 0       # first point of the current leg
    leg_end: int = 0         # the stop that ends it
    stops_made: int = 0
    actions: int = 0         # Nav2 actions sent (legs plus resends)
    result: Optional[str] = None  # None while active, then succeeded | failed | canceled
    accepted: bool = False   # Nav2 took the first action: later ones must not restart NAV-006's clock
    skipped: list[int] = field(default_factory=list)
    speed_authority: object | None = None
    lease_owner: Optional[str] = None

    def finish(self, result):
        self.result = result
        if self.speed_authority is not None:
            self.speed_authority.close()


def _blocked(grid: Optional[dict], x: float, y: float) -> bool:
    if not grid:
        return False
    origin = grid.get("origin") or {}
    dx, dy = x - float(origin.get("x", 0.0)), y - float(origin.get("y", 0.0))
    yaw = float(origin.get("yaw", 0.0))
    col = math.floor((math.cos(yaw) * dx + math.sin(yaw) * dy) / grid["resolution"])
    row = math.floor((-math.sin(yaw) * dx + math.cos(yaw) * dy) / grid["resolution"])
    if not (0 <= col < grid["width"] and 0 <= row < grid["height"]):
        return True
    return grid["data"][row * grid["width"] + col] >= BLOCKED_COST


def _heading(a, b) -> float:
    return math.atan2(b.y - a.y, b.x - a.x)


def _leg_spec(self, run: RouteRun):
    """The Nav2 goal for the current leg. Marks pass points that sit in an obstacle as skipped."""
    from .manager import NavGoalSpec
    grid = self.costmap_provider()
    pts, end = run.points, run.leg_end
    kept = []
    for i in range(run.leg_first, end):
        if pts[i].state != "pending":
            continue
        if _blocked(grid, pts[i].x, pts[i].y):
            pts[i].state = "skipped"
            run.skipped.append(i)
        else:
            kept.append(pts[i])
    chain = kept + [pts[end]]
    via = tuple(NavGoalSpec(p.x, p.y, _heading(p, chain[n + 1])) for n, p in enumerate(kept))
    stop = pts[end]
    before = kept[-1] if kept else (pts[end - 1] if end > 0 else None)
    yaw = stop.yaw if stop.yaw is not None else (_heading(before, stop) if before is not None else 0.0)
    return NavGoalSpec(stop.x, stop.y, yaw, via=via)


def _next_stop(run: RouteRun, start: int) -> int:
    return next(i for i in range(start, len(run.points)) if run.points[i].kind == STOP)


def _validated(points) -> list[RoutePoint]:
    from .manager import NavigationError
    pts = list(points)
    if not 1 <= len(pts) <= MAX_POINTS:
        raise NavigationError("VALIDATION_ERROR", f"a route takes 1..{MAX_POINTS} points")
    for p in pts:
        if p.kind not in (PASS, STOP) or not (math.isfinite(p.x) and math.isfinite(p.y)):
            raise NavigationError("VALIDATION_ERROR", "route points need finite x, y and kind pass|stop")
        if p.yaw is not None and not math.isfinite(p.yaw):
            raise NavigationError("VALIDATION_ERROR", "route point yaw must be finite")
    if pts[-1].kind != STOP:
        raise NavigationError("VALIDATION_ERROR", "the last route point must be a stop")
    return pts


def route(self, points, source: str = "api", correlation_id: str | None = None,
          lease_ttl_s: float | None = None, *, receipt_sink=None, lease_owner: str | None = None,
          expected_boot_id: UUID | None = None, expected_owner_generation: int | None = None,
          reservation: UUID | None = None, road_speed_controlled: bool = False) -> RouteRun:
    """Admit a route like a goal (same gates, receipt and lease) and send its first leg."""
    from .manager import NavigationError
    from .road_speed import RoadSpeedAuthority
    run = RouteRun(_validated(points), lease_owner=lease_owner)
    if road_speed_controlled:
        if not correlation_id or lease_ttl_s is None or not lease_owner:
            raise NavigationError("VALIDATION_ERROR", "a controlled road route needs an owned goal lease")
        run.speed_authority = RoadSpeedAuthority()
    with self._lock:
        run.leg_end = _next_stop(run, 0)
        self.goal(_leg_spec(self, run), source=source, correlation_id=correlation_id,
                  lease_ttl_s=lease_ttl_s, lease_owner=lease_owner, receipt_sink=receipt_sink,
                  expected_boot_id=expected_boot_id, expected_owner_generation=expected_owner_generation,
                  reservation=reservation)
        current = self.native.current
        run.run_id = current.run_id if current is not None else None
        run.actions = 1
        self._route = run
    return run


def route_extend(self, points, *, correlation_id: str | None = None,
                 lease_ttl_s: float | None = None, lease_owner: str | None = None,
                 expected_boot_id: UUID | None = None, expected_owner_generation: int | None = None,
                 road_speed_controlled: bool = False, receipt_sink=None) -> RouteRun:
    """Preemptively replace an active route's points without cancelling or closing its native run."""
    from core_common.protocol.schemas import NavigationState
    from .manager import _IDLE_STATES, NavigationError, _check_lease_ttl

    self._execution("unsupported")
    pts = _validated(points)
    if not correlation_id:
        raise NavigationError("VALIDATION_ERROR", "route extend requires a correlation_id")
    if lease_ttl_s is not None:
        _check_lease_ttl(lease_ttl_s)
    self.require_ready()
    executor = self._require_executor()
    if self._safety.estop:
        raise NavigationError("EMERGENCY_ACTIVE", "e-stop is active")
    if self.mapping_active:
        raise NavigationError("MAPPING_ACTIVE", "mapping session active")
    self._refuse_while_docking()
    with self._lock:
        if self._safety.estop:
            raise NavigationError("EMERGENCY_ACTIVE", "e-stop is active")
        if self.mapping_active:
            raise NavigationError("MAPPING_ACTIVE", "mapping session active")
        self._check_precision()
        modes = getattr(self, "_modes", None)
        if modes is not None:
            from core_features.command.arbitration import Mode
            if modes.mode is not Mode.NAVIGATION:
                raise NavigationError("MODE_CONFLICT", "route extend requires NAVIGATION mode")
        else:
            mode = getattr(self._state, "mode", None)
            if mode is not None and getattr(mode, "value", mode) != "NAVIGATION":
                raise NavigationError("MODE_CONFLICT", "route extend requires NAVIGATION mode")
        try:
            self.native.expect(expected_boot_id, expected_owner_generation)
        except ValueError as exc:
            raise NavigationError(str(exc), str(exc)) from exc
        run = self._route
        current = self.native.current
        if (run is None or run.result is not None or self._nav_state in _IDLE_STATES
                or current is None or current.phase == "TERMINAL" or run.run_id != current.run_id
                or self._active_correlation_id != correlation_id):
            raise NavigationError("GOAL_LEASE_NOT_ACTIVE", f"no active route {correlation_id!r}")
        now = self.lease_clock()
        if self._lease is not None:
            if now >= self._lease[1] or self._lease[0] != correlation_id or self._lease[2] != run.run_id:
                raise NavigationError("GOAL_LEASE_NOT_ACTIVE", f"no active leased route {correlation_id!r}")
            if lease_owner != self._lease[3]:
                raise NavigationError("FORBIDDEN", "only the token that sent this route may extend it")
        else:
            if lease_ttl_s is not None or road_speed_controlled or run.speed_authority is not None:
                raise NavigationError("GOAL_LEASE_NOT_ACTIVE", "no active leased route")
            if lease_owner != run.lease_owner:
                raise NavigationError("FORBIDDEN", "only the token that sent this route may extend it")
        if (run.speed_authority is not None) != bool(road_speed_controlled):
            raise NavigationError("VALIDATION_ERROR", "road_speed_controlled must match active route")
        probe = RouteRun(pts, run_id=run.run_id)
        probe.leg_end = _next_stop(probe, 0)
        spec = _leg_spec(self, probe)
        if self._active_spec is None or bool(self._active_spec.via) != bool(spec.via):
            raise NavigationError("ROUTE_EXTEND_ACTION_MISMATCH",
                                  "cannot extend across NavigateToPose and NavigateThroughPoses")
        try:
            send = getattr(executor, "send_native_goal", None)
            if send is not None:
                send(spec, run.run_id, correlation_id=correlation_id)
            else:
                executor.send_goal(spec, correlation_id=correlation_id)
        except Exception:
            self._native_mutate(self.native.update, run.run_id, phase=current.phase,
                               reason="BACKEND_RESULT_UNKNOWN")
            raise
        run.points = probe.points
        run.leg_first = 0
        run.leg_end = probe.leg_end
        run.skipped = probe.skipped
        run.actions += 1
        self._active_spec = spec
        self._set_state(NavigationState.PLANNING)
        if self._lease is not None and lease_ttl_s is not None:
            self._lease = (correlation_id, now + lease_ttl_s, run.run_id, lease_owner)
        if receipt_sink is not None:
            receipt_sink(current)
        return run


SEND_FAILED = "ROUTE_LEG_SEND_FAILED"


def route_continue(self, succeeded: bool, error: str | None, native_run_id: UUID | None):
    """A Nav2 action of the route ended. True: the next action is out and the run goes on. False: the end
    (arrived, or a leg that failed) goes to the normal result path as it is. An error string: the next action
    could not be sent, so the run ends as that failure even though the leg itself succeeded."""
    with self._lock:
        run = self._route
        if run is None or run.result is not None:
            return False
        if native_run_id is not None and run.run_id != native_run_id:
            return False
        if succeeded:
            run.points[run.leg_end].state = "stopped"
            run.stops_made += 1
            for i in range(run.leg_first, run.leg_end):
                if run.points[i].state == "pending":
                    run.points[i].state = "reached"
            if run.leg_end + 1 >= len(run.points):
                run.finish("succeeded")
                return False
            run.leg_first = run.leg_end + 1
            run.leg_end = _next_stop(run, run.leg_first)
        else:
            ahead = [i for i in range(run.leg_first, run.leg_end) if run.points[i].state == "pending"]
            if not ahead:
                run.finish("failed")
                return False
            run.points[ahead[0]].state = "skipped"
            run.skipped.append(ahead[0])
        try:
            spec = _leg_spec(self, run)
            send = getattr(self.executor, "send_native_goal", None)
            cid = self._active_correlation_id
            if send is not None:
                send(spec, run.run_id, correlation_id=cid)
            elif cid is None:
                self.executor.send_goal(spec)
            else:
                self.executor.send_goal(spec, correlation_id=cid)
        except Exception:
            run.finish("failed")
            return SEND_FAILED
        self._active_spec = spec  # fleet_goal() (SAF-003) follows the leg in progress
        run.actions += 1
        return True


def route_progress_kept(self) -> bool:
    """True from the second accepted action of an active route on: NAV-006 keeps counting from the first one, so
    a robot that aborts leg after leg without moving still trips it. The first acceptance restarts the clock."""
    run = self._route
    if run is None or run.result is not None:
        return False
    kept, run.accepted = run.accepted, True
    return kept and self._last_progress_pos is not None


def route_progress(self, x: float, y: float) -> None:
    run = self._route
    if run is None or run.result is not None:
        return
    for i in range(run.leg_first, run.leg_end):
        p = run.points[i]
        if p.state == "pending" and math.hypot(p.x - x, p.y - y) <= PASSED_RADIUS_M:
            p.state = "reached"


def route_closed(self, result: str) -> None:
    run = self._route
    if run is not None and run.result is None:
        run.finish(result)


def route_status(self) -> Optional[dict]:
    """What navigation/state shows: the current leg, the next stop, the points still ahead."""
    with self._lock:
        run = self._route
        if run is None:
            return None
        active = run.result is None
        stop = run.points[run.leg_end]
        return {
            "correlation_id": self._active_correlation_id if active else None,
            "run_id": str(run.run_id) if run.run_id else None,
            "active": active, "result": run.result,
            "legs": sum(p.kind == STOP for p in run.points), "leg": run.stops_made,
            "stops_made": run.stops_made, "actions": run.actions,
            "next_stop": {"index": run.leg_end, "x": stop.x, "y": stop.y} if active else None,
            "remaining": sum(p.state == "pending" for p in run.points),
            "skipped": list(run.skipped),
            "points": [{"x": p.x, "y": p.y, "kind": p.kind, "state": p.state} for p in run.points],
        }
