#!/usr/bin/env python3
"""Preflight gate and manifest builder for mixing sim and real OMX policy datasets.

Validates camera view contracts, LeRobot metadata parity via ``omx_two_arm_mix``,
sim/real/unrandomized frame share bounds, real-feedback readiness, and source
record preflight before returning ``tools/sim/omx_two_arm_policy.py`` round args.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import omx_two_arm_mix as mixing  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy/robot/omx"))
import cell_attempt_record  # noqa: E402

SCHEMA = "rosy.omx-policy-mix-manifest.v1"
RECORD_SCHEMA = "rosy.omx-policy-mix-record.v1"
TWO_ARM_VIEWS = ("top", "side", "a_wrist", "b_wrist")
SINGLE_ARM_VIEWS = ("top", "side", "wrist")
FORBIDDEN_VIEWS = frozenset({"front", "rs", "overview"})
ALLOWED_DOMAINS = frozenset({"sim", "real"})
ALLOWED_POLICIES = frozenset({"act", "smolvla"})
ALLOWED_SKILLS = frozenset({"grasp", "release"})

_IMAGE_PREFIX = "observation.images."
DROP = "drop"  # camera_map value: this recorded camera is removed in the conversion


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def extract_camera_views(info: dict) -> list[str]:
    """Return sorted camera view suffixes from ``observation.images.*`` features."""
    features = info.get("features") if isinstance(info, dict) else None
    if not isinstance(features, dict):
        return []
    return sorted(
        key[len(_IMAGE_PREFIX) :]
        for key in features
        if isinstance(key, str) and key.startswith(_IMAGE_PREFIX)
    )


def validate_camera_views(views: list[str]) -> list[str]:
    """Validate camera view names against the OMX canonical view contract."""
    errors: list[str] = []
    if not views:
        return ["no observation.images.<view> camera features found"]
    if any(not isinstance(view, str) or not view for view in views):
        errors.append(f"camera views must be non-empty strings, got {views!r}")
    forbidden = sorted(set(views) & FORBIDDEN_VIEWS)
    if forbidden:
        errors.append(f"forbidden legacy camera views present: {forbidden}")
    view_set = set(views)
    if "top" not in view_set:
        errors.append("missing required 'top' camera view")
    if "wrist" not in view_set and not ("a_wrist" in view_set and "b_wrist" in view_set):
        errors.append("missing required wrist view ('wrist' or both 'a_wrist' and 'b_wrist')")
    return errors


def apply_camera_map(views: list[str], camera_map) -> tuple[list[str], list[str]]:
    """(cell roles the dataset's cameras play, errors). Names are the recorder's labels, not roles (Purple-SY: rs=top D435, top=side)."""
    if not isinstance(camera_map, dict):
        return [], ["real dataset needs camera_map {recorded camera key: cell role}; use identity entries only after checking the frames"]
    errors: list[str] = []
    if set(camera_map) != set(views):
        errors.append(f"camera_map keys {sorted(camera_map)} must be exactly the dataset cameras {views}")
    valid = set(TWO_ARM_VIEWS) | set(SINGLE_ARM_VIEWS) | {DROP}
    bad = sorted(str(v) for v in camera_map.values() if not isinstance(v, str) or v not in valid)
    if bad:
        errors.append(f"camera_map roles {bad} are not in {sorted(valid)}")
    roles = [v for v in camera_map.values() if isinstance(v, str) and v in valid and v != DROP]
    if len(roles) != len(set(roles)):
        errors.append(f"camera_map assigns one role to two cameras: {camera_map}")
    renamed = {k: v for k, v in camera_map.items() if k != v}
    if renamed:
        errors.append(f"cameras {renamed} must be renamed on disk (convert the dataset) before it can be aggregated")
    return sorted(set(roles)), errors


def inspect_dataset(
    root: Path | str,
    *,
    domain: str,
    randomized: bool = True,
    weight: int = 1,
    source_records: list[dict] | None = None,
    camera_map: dict | None = None,
) -> dict:
    """Inspect a single LeRobot dataset directory and collect fail-closed errors."""
    errors: list[str] = []
    if domain not in ALLOWED_DOMAINS:
        errors.append(f"invalid domain {domain!r}; expected one of {sorted(ALLOWED_DOMAINS)}")
    if not _is_int(weight) or weight < 1:
        errors.append(f"invalid weight {weight!r}; expected int >= 1")
    if not isinstance(randomized, bool):
        errors.append(f"invalid randomized flag {randomized!r}; expected bool")

    root_path = Path(root)
    goal_mode = mixing._goal_mode(root_path)
    fps = robot_type = episodes = frames = None
    views: list[str] = []
    roles: list[str] = []

    try:
        info = mixing._info(root_path)
    except (ValueError, OSError) as exc:
        errors.append(str(exc))
    else:
        if not isinstance(info, dict):
            errors.append(f"{root_path} meta/info.json must be a JSON object")
        else:
            fps = info.get("fps")
            robot_type = info.get("robot_type")
            if not isinstance(info.get("features"), dict):
                errors.append(f"{root_path} meta/info.json missing dict 'features'")
            views = extract_camera_views(info)
            if camera_map is None and domain != "real":
                roles = views
            else:
                roles, map_errors = apply_camera_map(views, camera_map)
                errors.extend(map_errors)
            errors.extend(validate_camera_views(roles))
            frames = info.get("total_frames")
            episodes = info.get("total_episodes")
            if not _is_int(frames) or frames <= 0:
                errors.append(f"{root_path} total_frames must be positive int, got {frames!r}")
            if not _is_int(episodes) or episodes <= 0:
                errors.append(f"{root_path} total_episodes must be positive int, got {episodes!r}")

    generic_rigid_count = 0
    if source_records is not None:
        if not isinstance(source_records, list):
            errors.append("source_records must be a list of dicts")
        else:
            for idx, rec in enumerate(source_records):
                if not isinstance(rec, dict):
                    errors.append(f"source_records[{idx}] must be a dict")
                    continue
                if rec.get("schema") == cell_attempt_record.SCHEMA:  # an attempt record maps to the mix record after its own validation
                    errors.extend(f"source_records[{idx}] attempt record: {e}" for e in cell_attempt_record.validate(rec))
                    rec = cell_attempt_record.as_mix_record(rec)
                if rec.get("schema") != RECORD_SCHEMA:
                    errors.append(
                        f"source_records[{idx}] invalid schema {rec.get('schema')!r}; expected {RECORD_SCHEMA!r}"
                    )
                if rec.get("sim_preflight_ok") is not True:
                    errors.append(f"source_records[{idx}] sim_preflight_ok must be True")
                if rec.get("generic_rigid") is True or rec.get("object_id") == "generic_rigid":
                    generic_rigid_count += 1

    return {
        "root": str(root_path),
        "domain": domain,
        "randomized": randomized,
        "weight": weight,
        "fps": fps,
        "robot_type": robot_type,
        "goal_mode": goal_mode,
        "views": views,
        "camera_map": camera_map,
        "roles": roles,
        "episodes": episodes,
        "frames": frames,
        "generic_rigid_count": generic_rigid_count,
        "errors": errors,
    }


def _parse_entries(raw_entries, domain: str, reasons: list[str]) -> list[dict]:
    if raw_entries is None:
        return []
    if not isinstance(raw_entries, (list, tuple)):
        reasons.append(f"{domain} entries must be a list or tuple")
        return []
    parsed: list[dict] = []
    for idx, entry in enumerate(raw_entries):
        if isinstance(entry, (str, Path)):
            parsed.append({"root": entry, "weight": 1, "randomized": True, "source_records": None, "camera_map": None})
        elif isinstance(entry, dict):
            root = entry.get("root")
            if not isinstance(root, (str, Path)) or not str(root).strip():
                reasons.append(f"{domain}[{idx}] entry missing valid 'root'")
                continue
            weight = entry.get("weight", 1)
            if domain == "sim" and (not _is_int(weight) or weight != 1):
                reasons.append(f"sim:{root}: sim_parts entries must have weight=1, got {weight!r}")
            parsed.append(
                {
                    "root": root,
                    "weight": 1 if domain == "sim" else weight,
                    "randomized": entry.get("randomized", True),
                    "source_records": entry.get("source_records"),
                    "camera_map": entry.get("camera_map"),
                }
            )
        else:
            reasons.append(f"{domain}[{idx}] entry must be path or dict, got {type(entry).__name__}")
    return parsed


def _check_feedback_report(feedback_report, reasons: list[str]) -> None:
    if feedback_report is None:
        return
    if not isinstance(feedback_report, dict):
        reasons.append("feedback_report must be a dict")
        return
    if feedback_report.get("camera_recal_required") is True:
        reasons.append("feedback_report requires camera recalibration")
    if feedback_report.get("promote_allowed") is False:
        reasons.append("feedback_report has promote_allowed=False")
    if "summary" in feedback_report:
        summary = feedback_report["summary"]
        if not isinstance(summary, dict):
            reasons.append("feedback_report.summary must be a dict")
            return
    else:
        summary = {}
    false_green = summary.get("false_green_count", 0)
    if not _is_int(false_green) or false_green != 0:
        reasons.append(f"feedback_report has invalid false_green_count={false_green!r}")


def _write_manifest(out_dir: Path | str | None, manifest: dict) -> None:
    if out_dir is None:
        return
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    (out_path / "mix_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def build_mix_manifest(
    sim_parts,
    real_extras=None,
    *,
    skill: str = "grasp",
    policy: str = "act",
    max_unrandomized_share: float = 0.25,
    max_real_share: float = 0.70,
    min_sim_share: float = 0.30,
    feedback_report=None,
    out_dir: Path | str | None = None,
) -> dict:
    """Validate datasets and mix constraints, returning a fail-closed manifest dict."""
    reasons: list[str] = []
    if skill not in ALLOWED_SKILLS:
        reasons.append(f"unsupported skill {skill!r}; expected one of {sorted(ALLOWED_SKILLS)}")
    if policy not in ALLOWED_POLICIES:
        reasons.append(f"unsupported policy {policy!r}; expected one of {sorted(ALLOWED_POLICIES)}")

    sim_entries = _parse_entries(sim_parts, "sim", reasons)
    real_entries = _parse_entries(real_extras, "real", reasons)
    if not sim_entries:
        reasons.append("at least one sim dataset is required")

    sim_datasets = [
        inspect_dataset(
            e["root"],
            domain="sim",
            randomized=e["randomized"],
            weight=1,
            source_records=e["source_records"],
            camera_map=e["camera_map"],
        )
        for e in sim_entries
    ]
    real_datasets = [
        inspect_dataset(
            e["root"],
            domain="real",
            randomized=e["randomized"],
            weight=e["weight"],
            source_records=e["source_records"],
            camera_map=e["camera_map"],
        )
        for e in real_entries
    ]
    datasets = sim_datasets + real_datasets
    for ds in datasets:
        for err in ds["errors"]:
            reasons.append(f"{ds['domain']}:{ds['root']}: {err}")

    mix: dict = {}
    if datasets and all(not ds["errors"] for ds in datasets):
        try:
            _, mix = mixing.weighted_roots(
                [ds["root"] for ds in sim_datasets],
                [ds["root"] for ds in real_datasets],
                [ds["weight"] for ds in real_datasets],
            )
        except ValueError as exc:
            reasons.append(str(exc))

    def _pos_int(val) -> int:
        return val if _is_int(val) and val > 0 else 0

    def _eff_weight(ds: dict) -> int:
        if ds["domain"] == "sim":
            return 1
        return ds["weight"] if _is_int(ds["weight"]) and ds["weight"] >= 1 else 0

    sim_frames = sum(_pos_int(ds["frames"]) for ds in sim_datasets)
    real_frames = sum(_pos_int(ds["frames"]) * _eff_weight(ds) for ds in real_datasets)
    total_frames = sim_frames + real_frames
    unrandomized_frames = sum(
        _pos_int(ds["frames"]) * _eff_weight(ds)
        for ds in datasets
        if ds["randomized"] is False
    )
    episodes = sum(_pos_int(ds["episodes"]) for ds in datasets)
    generic_rigid_records = sum(ds["generic_rigid_count"] for ds in datasets)

    if total_frames > 0:
        sim_share = round(sim_frames / total_frames, 4)
        real_share = round(real_frames / total_frames, 4)
        unrandomized_share = round(unrandomized_frames / total_frames, 4)
    else:
        sim_share = real_share = unrandomized_share = 0.0

    if real_datasets and total_frames > 0:
        if sim_share < min_sim_share:
            reasons.append(f"sim_share {sim_share:.4f} < min_sim_share {min_sim_share:.4f}")
        if real_share > max_real_share:
            reasons.append(f"real_share {real_share:.4f} > max_real_share {max_real_share:.4f}")
    if total_frames > 0 and unrandomized_share > max_unrandomized_share:
        reasons.append(
            f"unrandomized_share {unrandomized_share:.4f} > max_unrandomized_share {max_unrandomized_share:.4f}"
        )

    _check_feedback_report(feedback_report, reasons)

    ok = len(reasons) == 0
    train_args: list[str] = []
    if ok:
        train_args = ["round", "--skill", skill, "--policy", policy]
        for ds in real_datasets:
            train_args.extend(["--extra-dataset", ds["root"], "--extra-dataset-weight", str(ds["weight"])])

    manifest = {
        "schema": SCHEMA,
        "ok": ok,
        "reasons": reasons,
        "skill": skill,
        "policy": policy,
        "totals": {
            "frames": total_frames,
            "episodes": episodes,
            "sim_frames": sim_frames,
            "real_frames": real_frames,
            "sim_share": sim_share,
            "real_share": real_share,
            "unrandomized_share": unrandomized_share,
            "generic_rigid_records": generic_rigid_records,
        },
        "datasets": datasets,
        "mix": mix,
        "train_args": train_args,
    }
    _write_manifest(out_dir, manifest)
    return manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build and validate an OMX sim+real policy mix manifest.")
    parser.add_argument("--sim", action="append", required=True, help="Sim LeRobot dataset directory")
    parser.add_argument("--real", action="append", default=[], help="Real LeRobot dataset directory")
    parser.add_argument("--real-weight", action="append", type=int, default=[], help="Copy weight for --real")
    parser.add_argument("--real-camera-map", action="append", default=[], help="PATH:key=role,key=role for one --real (role drop removes a camera)")
    parser.add_argument("--unrandomized-real", action="store_true", help="Mark real datasets as unrandomized")
    parser.add_argument("--skill", default="grasp", help="Target skill (grasp or release)")
    parser.add_argument("--policy", default="act", help="Target policy family (act or smolvla)")
    parser.add_argument("--feedback-report", type=Path, default=None, help="Path to real feedback report JSON")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory to write mix_manifest.json")
    args = parser.parse_args(argv)

    cli_reasons: list[str] = []
    real_paths = args.real or []
    raw_weights = args.real_weight or []
    real_extras = []
    if not real_paths:
        if raw_weights:
            cli_reasons.append(f"--real-weight provided without --real: {raw_weights}")
    else:
        if not raw_weights:
            weights = [1] * len(real_paths)
        elif len(raw_weights) == 1:
            weights = [raw_weights[0]] * len(real_paths)
        elif len(raw_weights) == len(real_paths):
            weights = list(raw_weights)
        else:
            cli_reasons.append(
                f"--real-weight count ({len(raw_weights)}) must be 1 or match --real count ({len(real_paths)})"
            )
            weights = [1] * len(real_paths)
        maps = {}
        for spec in args.real_camera_map:
            path, _, pairs = spec.rpartition(":")
            maps[path] = dict(p.split("=", 1) for p in pairs.split(",") if "=" in p)
        real_extras = [
            {"root": path, "weight": weight, "randomized": not args.unrandomized_real, "camera_map": maps.get(path)}
            for path, weight in zip(real_paths, weights)
        ]

    feedback_report = None
    if args.feedback_report is not None:
        try:
            feedback_report = json.loads(args.feedback_report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            cli_reasons.append(f"failed to read feedback report {args.feedback_report}: {exc}")

    manifest = build_mix_manifest(
        args.sim,
        real_extras,
        skill=args.skill,
        policy=args.policy,
        feedback_report=feedback_report,
        out_dir=None,
    )
    if cli_reasons:
        manifest["reasons"] = cli_reasons + manifest["reasons"]
        manifest["ok"] = False
        manifest["train_args"] = []
    _write_manifest(args.out_dir, manifest)
    print(json.dumps(manifest, indent=2))
    return 0 if manifest["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
