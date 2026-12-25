"""Frozen paths must exist and stay outside the Golden G1 source footprint.

FROZEN is the list of frozen areas (option C, 2026-11-30 table 4-2): agents change them only on a user
request or to fix a bug in that area. path -> why it is frozen.
"""

import ast
from pathlib import Path

import yaml

from _ast_imports import file_import_stmts, resolve_import_stmts

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "tools" / "harness"
FROZEN = {
    "learning/curation/pinky": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "learning/training/pinky": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "learning/evaluation/world_model": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "learning/training/world_model": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "learning/evaluation/decision": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "operations/prediction": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "operations/processes/cell": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "operations/signal_observation": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "operations/site_devices/dock/firmware": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "operations/site_devices/signal/firmware": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "middleware/devices/rasptank/profile": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "middleware/drive/planning/nav2/native_map": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "middleware/drive/runtime": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "integrations/messaging/discord": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "tools/ssh": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "tools/icons": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
    "tools/device_twin": "30일 개발 1건, 골든 경로 G1 밖, 2026-11-30",
    "tools/validation": "30일 개발 1건, 골든 경로 G1 밖, 2026-11-30",
    "operations/apps/games": "4-3 확인 항목, 경기 보드 G1 밖, 2026-12-03 사용자 '추천대로' 동결",
    "tools/perception_prototype": "30일 개발 0건, 골든 경로 G1 밖, 2026-11-30",
}


def _golden_paths() -> set[Path]:
    parts = yaml.safe_load((HARNESS / "platform_parts.yaml").read_text(encoding="utf-8"))
    golden = {
        path.relative_to(ROOT)
        for pattern in parts["app_subtrees"]
        if "golden" in pattern.lower()
        for path in ROOT.glob(pattern)
    }
    imports = set()
    for script in (ROOT / "tools" / "sim").glob("golden_g1*.py"):
        golden.add(script.relative_to(ROOT))
        imports.update(resolve_import_stmts(file_import_stmts(script), ""))
        # CHILD_PATHS, SOURCE_PATHS and subprocess targets are repository path literals.
        for node in ast.walk(ast.parse(script.read_text(encoding="utf-8"), filename=str(script))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "/" in node.value \
                    and not any(c.isspace() for c in node.value):  # docstrings are not paths
                path = Path(node.value)
                if not path.anchor and (ROOT / path).exists():
                    golden.add(path)

    for entry in parts["roots"]:
        if any(
            name == prefix or name.startswith(prefix + ".")
            for prefix in entry.get("import_prefix") or ()
            for name in imports
        ):
            golden.add(Path(entry["path"]))
    return golden


def test_frozen_paths_exist_and_are_outside_golden_g1():
    frozen = {Path(path) for path in FROZEN}
    assert frozen, "The frozen area list is empty"
    invalid = sorted(path.as_posix() for path in frozen if path.anchor or ".." in path.parts)
    assert not invalid, f"Frozen paths must be relative to the repository: {invalid}"
    missing = sorted(path.as_posix() for path in frozen if not (ROOT / path).exists())
    assert not missing, f"Missing frozen paths: {missing}"

    overlap = sorted(
        (path.as_posix(), active.as_posix())
        for path in frozen for active in _golden_paths()
        if path.is_relative_to(active) or active.is_relative_to(path)
    )
    assert not overlap, f"Frozen paths overlap Golden G1 (frozen, active): {overlap}"
