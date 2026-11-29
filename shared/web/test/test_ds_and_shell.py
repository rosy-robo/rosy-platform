"""Verify rosy-ds bundle, nav.json unified shell check, spec.yaml, and inbox.js flat details (D-1091)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_rosy_ds_spec_and_bundle_stay_in_sync():
    spec_doc = yaml.safe_load((ROOT / "rosy-ds/spec.yaml").read_text(encoding="utf-8"))
    for key in ("version", "adr", "entrypoints", "limits", "custom_elements", "logical_test_suites"):
        assert key in spec_doc, key
    assert len(spec_doc["custom_elements"]) == 16
    assert spec_doc["limits"]["details_page_max"] == 8
    assert spec_doc["limits"]["preact_freeze_count"] == 8
    assert _load("tools/build_ds.py", "build_ds").main(["--check"]) == 0


def test_nav_json_matches_fleet_and_learning_shells():
    counts = _load("tools/build_shell.py", "build_shell").check_nav_and_shells(ROOT / "nav.json")
    assert counts["pillars"] == 4
    assert counts["fleet_pages"] >= 10
    assert counts["learning_pages"] >= 7


def test_inbox_stuck_row_keeps_details_un_nested():
    source = (REPO / "applications/fleet/web/inbox.js").read_text(encoding="utf-8")
    assert "evidence.append(title, receipt, raw)" not in source
    assert re.search(r"item\.append\([^;]*\bevidence\b[^;]*\braw\b", source)


def test_bench_record_details_stay_flat_and_within_budget():
    html_text = (REPO / "deploy/robot/omx/bench_record.html").read_text(encoding="utf-8")
    total = len(re.findall(r"<details\b", html_text))
    assert total <= 8, f"bench_record.html exceeds D-1091 <details> ceiling 8: {total}"
    depth = 0
    for match in re.finditer(r"<(/?)details\b", html_text):
        depth += -1 if match.group(1) else 1
        assert depth <= 1, f"bench_record.html has nested <details> at offset {match.start()}"
