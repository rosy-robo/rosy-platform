"""Frozen paths must exist and stay outside the Golden G1 source footprint."""

import ast
from pathlib import Path

import yaml

from _ast_imports import file_import_stmts, resolve_import_stmts

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "tools" / "harness"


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
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "/" in node.value:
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
    lines = (HARNESS / "frozen_areas.txt").read_text(encoding="utf-8").splitlines()
    frozen = {Path(path) for line in lines if (path := line.partition("#")[0].strip())}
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
