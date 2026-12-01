"""The CORE contract parts a Fleet trip job reads (D-541 trip lease, D-550 10 goal lease, power health) for
virtual_core_fleet.py's Pinky. Stdlib only; the mixin uses the robot's lock, waypoints, mode and estop."""
from __future__ import annotations

import time
from typing import Any

#: Free drive only, under the trip and goal leases Fleet's job admission asks for (trip_admission JOB_CAPS).
#: No line follow exists here, so "authority required before any line follow" holds trivially.
BASE_CONTROLS = {"items": [{
    "kind": "base_velocity", "robot_kind": "pinky_pro", "drive_modes": ["free"],
    "trip_max_linear": 0.45, "trip_lease": True, "trip_lease_job": True,
    "goal_lease": True, "line_follow_authority_required": True}]}


class CoreContractMixin:
    def _lapse_leases(self) -> None:
        now = time.monotonic()
        for name in ("trip_lease", "goal_lease"):
            lease = getattr(self, name)
            if lease is not None and now >= lease["expires_at"]:
                setattr(self, name, None)
                if self.waypoints:
                    self.waypoints.clear()
                    self.mode, self.nav_state = "IDLE", "CANCELED"

    def power_health(self) -> dict[str, Any]:
        """CORE's read-only /api/v1/power/health (core_common PowerHealthResponse): a fresh, full virtual pack."""
        return {
            "power": {"mode": "ACTIVE", "devices": []},
            "battery": {"evidence": "fresh", "sample_age_s": 0.1, "stale_after_s": 5.0, "level": "ok",
                        "percent": 92.0, "filtered_voltage": 8.1, "charging_state": "unconfirmed",
                        "charging_evidence_age_s": None, "charging_latched": False, "shutdown_armed": False,
                        "shutdown_request_written": False, "remaining_runtime_s": None,
                        "remaining_runtime_reason": "virtual"},
            "policy": {"sleep_blockers": [], "deepest_available_mode": "ACTIVE", "deepest_mode_basis": "policy_target",
                       "battery_alert": "none", "idle_after_s": 0.0, "standby_after_s": 0.0,
                       "effective_idle_after_s": 0.0, "effective_standby_after_s": 0.0, "wake_sources": [],
                       "wake_sources_basis": "policy_supported_not_hardware_verified",
                       "api_wake_requires_running_os": True, "os_halt_remote_wake": "not_verified",
                       "lidar_standby_stop_enabled": False, "lidar_state_basis": "policy_intent"},
            "recommendation": "normal_idle_policy",
            "health": {},
        }

    def open_trip_lease(self, body: dict[str, Any], owner: str) -> tuple[int, dict[str, Any]]:
        with self.lock:
            self._lapse_leases()
            if self.is_arm:
                return 409, {"error": "NOT_A_MOBILE_ROBOT"}
            if self.estop:
                return 409, {"error": "EMERGENCY_ACTIVE"}
            held = self.trip_lease
            if held is not None and (held["lease_id"] != body.get("lease_id") or held["owner"] != owner):
                return 409, {"error": "TRIP_LEASED"}
            ttl = float(body.get("ttl_s") or 8.0)
            lease = {k: body.get(k) for k in ("lease_id", "trip_id", "holder", "operator_name", "job_id", "purpose")}
            self.trip_lease = {**lease, "ttl_s": ttl, "owner": owner, "expires_at": time.monotonic() + ttl}
            return 200, {"trip_lease": {**lease, "ttl_s": ttl}, "renewed": held is not None}

    def release_trip_lease(self, lease_id: str, owner: str) -> tuple[int, dict[str, Any]]:
        with self.lock:
            held = self.trip_lease
            if held is None or held["lease_id"] != lease_id:
                return 404, {"error": "NOT_FOUND"}
            if held["owner"] != owner:
                return 403, {"error": "FORBIDDEN"}
            self.trip_lease = None
            return 200, {"trip_lease_ended": True}

    def renew_goal_lease(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            self._lapse_leases()
            lease = self.goal_lease
            if lease is None or lease["correlation_id"] != body.get("correlation_id") or not self.waypoints:
                return 409, {"error": "GOAL_LEASE_NOT_ACTIVE"}
            lease["expires_at"] = time.monotonic() + float(body["ttl_s"])
            return 200, {"renewed": True, "correlation_id": lease["correlation_id"], "ttl_s": body["ttl_s"]}
