"""D-1091 — UI/UX v2.0 governance catalog: 5-suite mapping, file line ceiling, and DESIGN.md contract."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
REPO = TEST_DIR.parents[2]
CATALOG_PATH = TEST_DIR / "ui_test_suites.json"
DESIGN_PATH = REPO / "DESIGN.md"

EXPECTED_SUITES = (
    "1_tokens_and_parity",
    "2_components_and_gallery",
    "3_shell_ia_and_density",
    "4_safety_a11y_and_csp",
    "5_cross_app_sync",
)


def _load_catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def test_all_ui_tests_mapped_to_five_suites():
    """Every shared/web/test/test_*.py file on disk maps to exactly one of the 5 suites."""
    catalog = _load_catalog()
    suites = catalog["suites"]
    assert tuple(suites.keys()) == EXPECTED_SUITES or set(suites.keys()) == set(EXPECTED_SUITES), (
        f"suite keys {list(suites.keys())} != {list(EXPECTED_SUITES)}"
    )

    mapped: list[str] = []
    for suite_id in EXPECTED_SUITES:
        files = suites[suite_id]["files"]
        assert files, f"suite {suite_id} has no files"
        mapped.extend(files)

    counts = Counter(mapped)
    duplicates = sorted(name for name, count in counts.items() if count > 1)
    assert not duplicates, f"duplicate suite entries: {duplicates}"

    pending = catalog.get("pending_v2_tests") or {}
    overlap = sorted(set(mapped) & set(pending))
    assert not overlap, f"files listed in both suites and pending_v2_tests: {overlap}"
    bad_pending = sorted(name for name, sid in pending.items() if sid not in EXPECTED_SUITES)
    assert not bad_pending, f"pending_v2_tests entries map to unknown suites: {bad_pending}"

    disk_files = {p.name for p in TEST_DIR.glob("test_*.py")}
    mapped_set = set(mapped)
    allowed_set = mapped_set | set(pending)
    orphans = sorted(disk_files - allowed_set)
    missing = sorted(mapped_set - disk_files)
    assert not orphans, f"unmapped shared/web/test files: {orphans}"
    assert not missing, f"missing files listed in ui_test_suites.json: {missing}"


def test_ui_test_files_stay_within_line_ceiling():
    """All shared/web/test/test_*.py files stay <= max_lines (1500) unless listed in exceptions."""
    catalog = _load_catalog()
    max_lines = catalog["max_lines"]
    assert max_lines == 1500, f"expected max_lines == 1500, got {max_lines}"
    exceptions = catalog.get("exceptions") or {}

    over_ceiling = []
    for path in sorted(TEST_DIR.glob("test_*.py")):
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        limit = exceptions.get(path.name, max_lines)
        if line_count > limit:
            over_ceiling.append(f"{path.name}: {line_count} > {limit}")
    assert not over_ceiling, f"files exceed line ceiling: {over_ceiling}"

    disk_names = {p.name for p in TEST_DIR.glob("test_*.py")}
    stale = sorted(name for name in exceptions if name not in disk_names)
    assert not stale, f"stale exception entries in ui_test_suites.json: {stale}"


def test_design_md_documents_v2_governance_without_harbor_sync():
    """DESIGN.md stays concise (<= 120 lines), documents D-1091 v2.0, and makes zero HarborLogi claims."""
    text = DESIGN_PATH.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 120, f"DESIGN.md must stay <= 120 lines, got {len(lines)}"

    required_tokens = (
        "D-1091",
        "tokens.spec.json",
        "rosy-ds/",
        "rosy-runtime/",
        "site-ops",
        "robot-pilot",
        "learning",
        "<details> <= 8",
        "nesting == 0",
        *EXPECTED_SUITES,
    )
    missing = [token for token in required_tokens if token not in text]
    assert not missing, f"DESIGN.md missing required v2.0 governance tokens: {missing}"
    assert "harborlogi" not in text.lower(), "DESIGN.md must not contain HarborLogi sync claims"


def test_amended_ui_adrs_cite_d1091_constitution():
    """All 8 amended UI ADRs resolve uniquely under docs/adr/ and cite Amended by D-1091."""
    adr_dir = REPO / "docs" / "adr"
    amended_ids = (
        "D-345",
        "D-359",
        "D-396",
        "D-624",
        "D-639",
        "D-926",
        "D-945",
        "D-978",
    )
    for adr_id in amended_ids:
        matches = sorted(adr_dir.glob(f"{adr_id}-*.md"))
        assert len(matches) == 1, f"{adr_id} expected 1 ADR file under docs/adr/, got {[m.name for m in matches]}"
        adr_text = matches[0].read_text(encoding="utf-8")
        assert "Amended by D-1091" in adr_text, f"{matches[0].name} missing 'Amended by D-1091'"
