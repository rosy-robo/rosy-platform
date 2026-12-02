#!/usr/bin/env python3
"""Live AI + MuJoCo + Sim-Fleet + Read-Only World closed-loop rehearsal (D-1088 Slice 4A).

Exercises boundary fault injection, live Ollama OpenAI-compatible structured diagnosis
(via ``rosy.decision.structured_output.openai_chat`` over ``/v1/chat/completions``),
cross-venv MuJoCo 3.3.7 stepping, Gazebo Pinky event bridge, real Sim-Fleet FastAPI app, and Read-Only World SSE parity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable
import urllib.error
import urllib.request

SIM_DIR = Path(__file__).resolve().parent
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from coupled_gazebo_bridge import (  # noqa: E402
    DEFAULT_S3_LIMITS,
    CoupledGazeboBridge,
    compute_s3_arrival_observation,
)
from coupled_mujoco_bridge import (  # noqa: E402
    EVIDENCE_MUJOCO_CONTACT,
    CoupledMujocoBridge,
    MujocoCellRunner,
    WallClockPacer,
    make_s3_pickup_contact_verifier,
)
from coupled_sim_sandbox import CoupledSimSandbox, _ensure_repo_paths  # noqa: E402

_ensure_repo_paths()
from rosy.decision.structured_output import openai_chat, openai_reply  # noqa: E402

SCHEMA = "rosy.sim.live-loop-receipt.v1"
DIAGNOSIS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["fault_id", "severity", "recommended_action"],
    "properties": {
        "fault_id": {"type": "string"},
        "severity": {"type": "string", "enum": ["hold", "degraded", "nominal"]},
        "recommended_action": {"type": "string"},
    },
}


def make_minimal_world_bundle(root: Path, site_map_sha256: str) -> Path:
    """Create a minimal deterministic Read-Only ROSY World bundle matching ``site_map_sha256``."""
    bundle = root / "world-bundle"
    (bundle / "data").mkdir(parents=True, exist_ok=True)
    (bundle / "index.html").write_text("<html></html>\n", encoding="utf-8", newline="\n")
    (bundle / "SHA256SUMS.txt").write_text("", encoding="utf-8", newline="\n")
    (bundle / "manifest.json").write_text(
        json.dumps({"inputs": {"site-map/world_261026_v7_active.json": {"sha256": site_map_sha256}}}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (bundle / "data" / "site-map.json").write_text(
        json.dumps({"version": 7, "map": {"map_id": "world_261026", "places": [{"id": "S3", "x": -0.1914, "y": -0.207}], "edges": []}}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return bundle


def read_world_sse_once(world_url: str, world_id: str = "coupled-sim", timeout_s: float = 4.0) -> dict[str, Any]:
    """Read one live SSE frame from Read-Only ROSY World."""
    url = f"{world_url.rstrip('/')}/sim/stream?world={world_id}&max_events=1"
    with urllib.request.urlopen(url, timeout=timeout_s) as resp:
        event_line = resp.readline().decode("utf-8", errors="replace").strip()
        data_line = resp.readline().decode("utf-8", errors="replace")
    if event_line != "event: state" or not data_line.startswith("data: "):
        raise RuntimeError(f"unexpected SSE frame: {event_line!r} / {data_line!r}")
    return json.loads(data_line[6:])


class OllamaFaultAdvisor:
    """Fail-closed structured AI fault advisor using OpenAI-compatible ``/v1/chat/completions``."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "qwen3-vl:8b-instruct",
        timeout_s: float = 45.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = float(timeout_s)

    def __call__(self, summary: dict[str, Any]) -> dict[str, Any]:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are ROSY Fleet supervisor. Diagnose the active simulation boundary fault "
                    "and return compact JSON matching the schema."
                ),
            },
            {"role": "user", "content": json.dumps(summary, ensure_ascii=False, sort_keys=True)},
        ]
        body = openai_chat(
            self.model,
            messages,
            schema=DIAGNOSIS_SCHEMA,
            name="sim_fault_diagnosis",
            max_tokens=512,
        )
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(body, allow_nan=False, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as err:
            raise RuntimeError(f"AI_ADVISOR_UNAVAILABLE: {err}") from err
        return validate_diagnosis(openai_reply(raw, self.model, "INVALID_AI_DIAGNOSIS"))


def validate_diagnosis(payload: Any) -> dict[str, Any]:
    """Enforce fail-closed schema validation after OpenAI envelope decoding."""
    if (
        type(payload) is not dict
        or set(payload) != {"fault_id", "severity", "recommended_action"}
        or not isinstance(payload.get("fault_id"), str)
        or not payload["fault_id"].strip()
        or payload.get("severity") not in {"hold", "degraded", "nominal"}
        or not isinstance(payload.get("recommended_action"), str)
        or not payload["recommended_action"].strip()
    ):
        raise ValueError("INVALID_AI_DIAGNOSIS")
    return payload


def _run_mujoco_step(
    controller_url: str,
    *,
    mujoco_backend: str,
    mujoco_python: str | None,
    s3_physics_scene: bool = False,
) -> tuple[dict[str, Any], str]:
    if mujoco_python:
        cmd = [
            str(mujoco_python),
            str(SIM_DIR / "coupled_mujoco_bridge.py"),
            "--controller-url",
            controller_url,
            "--backend",
            "mujoco",
            "--once",
        ]
        if s3_physics_scene:
            cmd.append("--s3-physics-scene")
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(res.stdout.strip()), "mujoco"
    verifier = make_s3_pickup_contact_verifier() if s3_physics_scene else None
    runner = MujocoCellRunner(backend=mujoco_backend, pacer=WallClockPacer(), contact_verifier=verifier)
    bridge = CoupledMujocoBridge(controller_url, runner=runner, advance_downstream=True)
    return bridge.poll_once(), runner.backend


_S3_SAMPLE_POSE_M = [-0.1864, -0.197, -1.5508]


def _sample_s3_observation(s3_limits: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[float]]:
    limits = s3_limits if isinstance(s3_limits, dict) else DEFAULT_S3_LIMITS
    if isinstance(s3_limits, dict) and isinstance(s3_limits.get("reference_pose"), (list, tuple)):
        ref = s3_limits["reference_pose"]
        pose = [round(float(ref[0]) + 0.005, 6), round(float(ref[1]) + 0.005, 6), round(float(ref[2]) + 0.02, 6)]
    else:
        pose = list(_S3_SAMPLE_POSE_M)
    samples = [
        {"sim_time_s": 10.0 + i * 0.5, "pose_xy_yaw": list(pose), "linear_m_s": 0.0, "angular_rad_s": 0.0}
        for i in range(4)
    ]
    return compute_s3_arrival_observation(samples, limits, wall_elapsed_s=1.5), pose


def run_live_loop_rehearsal(
    *,
    work_dir: Path,
    site_map_sha256: str | None = None,
    world_spec_sha256: str | None = None,
    physics_sha256: str | None = None,
    s3_limits: dict[str, Any] | None = None,
    mujoco_backend: str = "auto",
    mujoco_python: str | None = None,
    s3_physics_scene: bool = False,
    ai_advisor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute fault-hold + AI diagnosis + recovery + nominal closed-loop rehearsal."""
    from fastapi.testclient import TestClient

    sha = site_map_sha256 or hashlib.sha256(b"coupled-sim-live-loop").hexdigest()
    work_dir.mkdir(parents=True, exist_ok=True)
    bundle = make_minimal_world_bundle(work_dir, sha)
    advisor = ai_advisor or (lambda s: {"fault_id": str(s.get("fault_id")), "severity": "hold", "recommended_action": "hold_and_clear"})

    diagnoses: list[dict[str, Any]] = []
    phases: dict[str, Any] = {}

    with CoupledSimSandbox(work_dir=work_dir / "sandbox", world_bundle_dir=bundle, site_map_sha256=sha) as sb:
        gazebo = CoupledGazeboBridge(sb.sim_url, robot_id="rosy_45")
        obs, s3_pose_m = _sample_s3_observation(s3_limits)
        assert obs["in_bounds"] and obs["bed_velocity_measured"]

        with TestClient(sb.app) as client:
            fleet_state = client.get("/api/fleet/state", headers=sb.auth_headers)
            fleet_state.raise_for_status()
            fleet_online = fleet_state.json()["fleet"]["online"]
            phases["fleet_online"] = fleet_online
            assert fleet_online == 6

            # Fault 1: pinky.tangled_or_stall
            sb.set_fault("pinky.tangled_or_stall", True, {"robot_id": "rosy_45"})
            clamped = gazebo.filter_cmd_vel(0.25, -0.1)
            assert clamped == (0.0, 0.0)
            diagnoses.append(advisor({"fault_id": "pinky.tangled_or_stall", "cmd_vel": list(clamped), "cargo_state": "ON_PINKY"}))
            sb.set_fault("pinky.tangled_or_stall", False)
            restored = gazebo.filter_cmd_vel(0.25, -0.1)
            assert restored == (0.25, -0.1)
            phases["fault_tangled"] = {"clamped": list(clamped), "restored": list(restored)}

            # Fault 2: arm.usb_unplugged blocks S3 arrival until recovered
            sb.set_fault("arm.usb_unplugged", True, {"arm_id": "arm_s"})
            refused_s3 = gazebo.report_s3_arrival(obs)
            assert refused_s3["accepted"] is False and refused_s3["reason"] == "ARM_USB_UNPLUGGED:arm_s"
            diagnoses.append(advisor({"fault_id": "arm.usb_unplugged", "reply": refused_s3}))
            sb.set_fault("arm.usb_unplugged", False)
            phases["fault_arm_usb"] = refused_s3

            # Nominal S3 handoff -> HANDOFF_AT_S3
            s3_ok = gazebo.report_s3_arrival(obs)
            assert s3_ok["accepted"] is True and s3_ok["cargo_state"] == "HANDOFF_AT_S3"
            phases["s3_arrived"] = s3_ok

            # Fault 3: bridge.seq_conflict_409 holds MuJoCo handoff cleanly, then recovers
            sb.set_fault("bridge.seq_conflict_409", True, {"arm_id": "arm_s"})
            held, _ = _run_mujoco_step(
                sb.sim_url,
                mujoco_backend=mujoco_backend,
                mujoco_python=mujoco_python,
                s3_physics_scene=s3_physics_scene,
            )
            assert held["action"] == "cargo_lifted_held" and held["cargo_state"] == "HANDOFF_AT_S3"
            assert held["reply"]["status_code"] == 409
            diagnoses.append(advisor({"fault_id": "bridge.seq_conflict_409", "reply": held["reply"]}))
            sb.set_fault("bridge.seq_conflict_409", False)
            phases["fault_bridge_409"] = held["reply"]

            # Phase 2: Full closed-loop recovery to ON_SHIP + departure + Read-Only World SSE
            done, used_backend = _run_mujoco_step(
                sb.sim_url,
                mujoco_backend=mujoco_backend,
                mujoco_python=mujoco_python,
                s3_physics_scene=s3_physics_scene,
            )
            grasp = done.get("grasp") if isinstance(done.get("grasp"), dict) else {}
            if done.get("cargo_state") == "ON_SHIP":
                dep = gazebo.check_departure_permission()
                assert dep["permitted"] is True
            else:
                dep = gazebo.check_departure_permission()
            sse = read_world_sse_once(sb.world_url, world_id=sb.world_id)
            assert sse["read_only"] is True
            assert sse["parity"]["ok"] is True
            assert sse["inconclusive"] is False
            parity_fingerprint = sb.controller.build_world_state()["parity"] if sb.controller is not None else {}
            phases["nominal_complete"] = {
                "cargo_state": done.get("cargo_state"),
                "departure": dep,
                "world_sse_parity_ok": sse["parity"]["ok"],
                "world_sse_read_only": sse["read_only"],
                "world_sse_inconclusive": sse["inconclusive"],
            }

    reached_on_ship = done.get("cargo_state") == "ON_SHIP"
    evidence_kind = grasp.get("evidence_kind")
    if used_backend == "stub" or sse.get("stream_mode") == "synthetic_demo":
        evidence = {
            "stream_mode": "synthetic_demo",
            "claim_scope": "contract_only",
            "contact_claim": "not_evaluated",
            "evidence_kind": evidence_kind or "contract_stub",
            "physics_verified": False,
            "overall_verdict": "contract_pass_physics_pending",
        }
    elif used_backend == "mujoco" and reached_on_ship and evidence_kind == EVIDENCE_MUJOCO_CONTACT:
        evidence = {
            "stream_mode": "live",
            "claim_scope": "geometry_vision_and_act_policy",
            "contact_claim": "mujoco_geometry_and_contact_candidate",
            "evidence_kind": EVIDENCE_MUJOCO_CONTACT,
            "physics_verified": True,
            "overall_verdict": "mujoco_contact_passed",
        }
    else:
        evidence = {
            "stream_mode": str(sse.get("stream_mode") or "live"),
            "claim_scope": str(grasp.get("claim_scope") or "contact_unverified"),
            "contact_claim": "not_evaluated",
            "evidence_kind": str(evidence_kind or "minimal_mjcf_no_contact"),
            "physics_verified": False,
            "overall_verdict": "contact_unverified_hold",
        }
    stages = (
        ["c2_departure", "s1_yield", "s3_stop", "cell_claim", "arm_s_to_belt", "belt_transit", "ab_stack"]
        if reached_on_ship
        else ["c2_departure", "s1_yield", "s3_stop", "cell_claim"]
    )
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "all_passed": reached_on_ship,
        **evidence,
        "backend": "coupled",
        "adapter": "gazebo",
        "mujoco_backend": used_backend,
        "world_parity_ok": True,
        "parity": parity_fingerprint,
        "rtf": sse.get("rtf", 1.0),
        "stages": stages,
        "s3_stop": {
            "pose_m": s3_pose_m,
            "dx_m": obs["dx_m"],
            "dy_m": obs["dy_m"],
            "dyaw_rad": obs["dyaw_rad"],
            "in_bounds": obs["in_bounds"],
        },
        "cargo_state": done.get("cargo_state"),
        "ai_diagnoses": diagnoses,
        "phases": phases,
    }
    if isinstance(grasp.get("contact"), dict):
        out["contact"] = dict(grasp["contact"])
    if world_spec_sha256:
        out["world_spec_sha256"] = world_spec_sha256
    if physics_sha256:
        out["physics_sha256"] = physics_sha256
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--mujoco-backend", default="auto", choices=("auto", "mujoco", "stub"))
    parser.add_argument("--mujoco-python", default=None)
    parser.add_argument("--s3-physics-scene", action="store_true")
    parser.add_argument("--world-spec-sha256", default=None)
    parser.add_argument("--physics-sha256", default=None)
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--ollama-model", default="qwen3-vl:8b-instruct")
    parser.add_argument("--no-ai", action="store_true")
    args = parser.parse_args(argv)

    advisor = None if args.no_ai else OllamaFaultAdvisor(args.ollama_url, args.ollama_model)
    receipt = run_live_loop_rehearsal(
        work_dir=args.work_dir,
        world_spec_sha256=args.world_spec_sha256,
        physics_sha256=args.physics_sha256,
        mujoco_backend=args.mujoco_backend,
        mujoco_python=args.mujoco_python,
        s3_physics_scene=args.s3_physics_scene,
        ai_advisor=advisor,
    )
    rendered = json.dumps(receipt, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return 0 if receipt["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
