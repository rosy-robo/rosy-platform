"""One id per Track B attempt: rosy.omx-attempt-record.v1 (stage 6). It only links the other stages' outputs by digest or id.

observation (camera digests, drift verdict) -> object model -> candidates and the chosen one -> verify job (id, state) -> execution outcome
(a row of attempts.jsonl) -> dataset episode ref. Proposal data: allow_direct_actuation is always false; nothing here moves an arm or reaches a host.
as_mix_record() maps a record to rosy.omx-policy-mix-record.v1 so omx_policy_mix_manifest accepts it as a source record.
"""
from __future__ import annotations

import hashlib
import json

SCHEMA, MIX_SCHEMA = "rosy.omx-attempt-record.v1", "rosy.omx-policy-mix-record.v1"
JOB_STATES = ("queued", "waiting_for_host", "running", "done", "failed")


def digest(obj) -> str:
    """16 hex chars of the canonical JSON (or of raw bytes)."""
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def build(*, arm, camera_digests, drift, object_model, candidates, chosen, job=None, job_hosts=(), execution=None, dataset=None, preflight_ok=None) -> dict:
    """camera_digests: {role: digest}; drift: the drift_gate dict or None; job: a compute-job.v1 dict or None; execution/dataset: see attach_*."""
    om = object_model or {}
    rec = dict(schema=SCHEMA, attempt_id="att-" + digest([camera_digests, om.get("obb"), om.get("hull_xy_mm")]), arm=arm, allow_direct_actuation=False,
               observation=dict(camera_digests=dict(camera_digests), drift=None if drift is None else dict(
                   allow_motion=drift.get("allow_motion"), blocked_cameras=list(drift.get("blocked_cameras") or []))),
               object_model=dict(digest=digest(om), shape=om.get("shape"), confidence=om.get("confidence"), catalog_match=om.get("catalog_match"),
                                 issues=list(om.get("issues") or [])),
               candidates=dict(digest=digest(candidates), count=len((candidates or {}).get("candidates") or [])), chosen=chosen,
               verify=None if job is None else dict(job_id="job-" + digest(job), kind=job["kind"], state=job["state"], hosts=list(job_hosts)),
               preflight_ok=preflight_ok, execution=execution, dataset=dataset)
    return rec


def attach_execution(rec: dict, row: dict, episode_ref=None) -> dict:
    """Return rec with the real outcome from an attempts.jsonl / omx_real_feedback row, and the dataset episode it produced (if any)."""
    out = dict(rec, execution=dict(outcome=row.get("outcome"), ref=row.get("attempt_id") or row.get("id")))
    return dict(out, dataset=dict(episode_ref=episode_ref)) if episode_ref else out


def validate(rec) -> list[str]:
    """Reasons the record is not usable (empty list = ok)."""
    if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
        return ["schema"]
    bad = []
    if not str(rec.get("attempt_id", "")).startswith("att-"):
        bad.append("attempt_id")
    if rec.get("allow_direct_actuation") is not False:
        bad.append("allow_direct_actuation")
    obs = rec.get("observation") or {}
    if not obs.get("camera_digests") or not all(obs["camera_digests"].values()):
        bad.append("observation.camera_digests")
    if not (rec.get("object_model") or {}).get("digest"):
        bad.append("object_model")
    v = rec.get("verify")
    if v is not None and (not str(v.get("job_id", "")).startswith("job-") or v.get("state") not in JOB_STATES):
        bad.append("verify")
    if rec.get("chosen") is not None and not isinstance(rec["chosen"], dict):
        bad.append("chosen")
    if rec.get("execution") is not None and not (rec["execution"] or {}).get("outcome"):
        bad.append("execution.outcome")
    return bad


def as_mix_record(rec: dict) -> dict:
    """The omx-policy-mix-record.v1 view of an attempt record. sim_preflight_ok needs the verify job done or the virtual preflight green."""
    v = rec.get("verify") or {}
    ok = rec.get("preflight_ok") is True or v.get("state") == "done"
    generic = (rec.get("object_model") or {}).get("catalog_match") is None
    return dict(schema=MIX_SCHEMA, domain="real", arm=rec.get("arm"), cameras=sorted((rec.get("observation") or {}).get("camera_digests") or []),
                object_id="generic_rigid" if generic else rec["object_model"]["catalog_match"], generic_rigid=generic, sim_preflight_ok=bool(ok),
                skill="grasp", attempt_id=rec.get("attempt_id"))
