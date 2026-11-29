"""Declarative nav.json validator and unified static shell check entrypoint (D-1091)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
NAV_PATH = ROOT / "nav.json"


def check_nav_and_shells(nav_path: Path = NAV_PATH) -> dict[str, int]:
    nav = json.loads(nav_path.read_text(encoding="utf-8"))
    if nav.get("schemaVersion") != 1:
        raise ValueError(f"Unsupported nav.json schemaVersion: {nav.get('schemaVersion')}")
    pillars = [p["id"] for p in nav.get("pillars", [])]
    if pillars != ["site-ops", "robot-pilot", "learning", "harbor"]:
        raise ValueError(f"Unexpected 4-pillar order: {pillars}")

    inv = nav.get("ownershipInvariants20261117", {})
    if not (inv.get("switcherMovesNavigationOnly") and inv.get("estopStopsCoLocatedOmxArm")):
        raise ValueError("Missing 2026-11-17 ownership safety invariants in nav.json")

    shells = nav["shells"]
    fleet_cfg = shells["fleet"]
    fleet_mod = runpy.run_path(str(REPO / fleet_cfg["compiler"]))
    if set(fleet_cfg["pages"]) != set(fleet_mod["PAGES"]):
        raise ValueError(f"nav.json fleet.pages mismatch: {set(fleet_cfg['pages']) ^ set(fleet_mod['PAGES'])}")
    if set(fleet_cfg["documentPages"]) != set(fleet_mod["DOCUMENT_PAGES"]):
        raise ValueError("nav.json fleet.documentPages mismatch")

    learning_cfg = shells["learning"]
    learning_mod = runpy.run_path(str(REPO / learning_cfg["compiler"]))
    if set(learning_cfg["pages"]) != set(learning_mod["PAGES"]):
        raise ValueError(f"nav.json learning.pages mismatch: {set(learning_cfg['pages']) ^ set(learning_mod['PAGES'])}")

    for compiler_rel in (fleet_cfg["compiler"], learning_cfg["compiler"]):
        res = subprocess.run([sys.executable, str(REPO / compiler_rel), "--check"], capture_output=True, text=True)
        if res.returncode != 0:
            raise SystemExit(f"{compiler_rel} --check failed:\n{res.stdout}\n{res.stderr}")

    return {
        "pillars": len(pillars),
        "fleet_pages": len(fleet_cfg["pages"]) + len(fleet_cfg["documentPages"]),
        "learning_pages": len(learning_cfg["pages"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify nav.json and all static HTML shell slots.")
    parser.parse_args(argv)
    counts = check_nav_and_shells(NAV_PATH)
    print(f"Unified shell check OK (pillars={counts['pillars']}, fleet={counts['fleet_pages']}, learning={counts['learning_pages']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
