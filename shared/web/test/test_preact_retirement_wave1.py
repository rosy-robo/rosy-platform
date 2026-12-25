"""Preact/htm retirement contract checks across all ROSY product surfaces."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

PRODUCT_ROOTS = ("applications", "middleware", "operations", "learning", "deploy")
SKIP_PARTS = {"test", "tests", "vendor", "node_modules", ".worktrees", "build", "dist", "__pycache__"}
RETIRED_FILES = (
    "applications/fleet/web/shared/cockpit-telemetry.js",
    "applications/fleet/web/roster-presentation.js",
    "applications/fleet/web/cell/cell-job-panel.js",
    "applications/fleet/web/shared/cell-context-panel.js",
    "applications/fleet/web/shared/cockpit-hosts.js",
    "applications/fleet/web/cell/cell-cockpit-stage.js",
    "applications/fleet/web/cell/arm-incident-clear.js",
    "applications/fleet/web/roster-workspace.js",
    "applications/fleet/web/localization-panel.js",
)
ARM_INCIDENT_CLEAR = "applications/fleet/web/cell/arm-incident-clear.js"
COCKPIT_HOSTS = "applications/fleet/web/shared/cockpit-hosts.js"
DEAD_FILES = (
    "shared/web/preact-ui.js",
    "shared/web/vendor/htm-preact.esm.min.js",
    "shared/web/vendor/htm-preact.LICENSE",
    "operations/fleet/test/web/preact-ui-bridge.test.mjs",
)
FORBIDDEN_IMPORTS = re.compile(r"preact-ui\.js|htm-preact(?:\.esm\.min\.js)?")
INNER_HTML = re.compile(r"\.innerHTML\b")


def _product_web_files():
    for root in PRODUCT_ROOTS:
        base = REPO / root
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix in (".js", ".mjs", ".html") and path.is_file():
                if not (SKIP_PARTS & set(path.relative_to(REPO).parts)):
                    yield path


def test_wave1_files_have_no_preact_or_htm_imports() -> None:
    for rel in RETIRED_FILES:
        text = (REPO / rel).read_text(encoding="utf-8")
        assert not FORBIDDEN_IMPORTS.search(text), f"{rel} still references preact-ui.js or htm-preact"
        assert not INNER_HTML.search(text), f"{rel} uses innerHTML"


def test_zero_preact_or_htm_imports_across_all_product_web_files() -> None:
    offenders = []
    for path in _product_web_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if FORBIDDEN_IMPORTS.search(text):
            offenders.append(path.relative_to(REPO).as_posix())
    assert not offenders, f"product files still import preact-ui.js or htm-preact: {offenders}"


def test_cockpit_telemetry_drops_preact_battery_meter_component() -> None:
    text = (REPO / "applications/fleet/web/shared/cockpit-telemetry.js").read_text(encoding="utf-8")
    assert not re.search(r"export\s+function\s+BatteryMeter\b", text)
    for sym in ("batteryMeterState", "createBatteryMeter", "patchBatteryMeter", "createCockpitHud", "bindDisclosureMemory", "createTelemetryTrace"):
        assert re.search(rf"export\s+function\s+{sym}\b", text), f"missing export {sym}"


def test_cockpit_hosts_exports_pure_dom_helpers_only() -> None:
    text = (REPO / COCKPIT_HOSTS).read_text(encoding="utf-8")
    for retired in ("Robot3dHost", "TelemetryChartHost", "PanelKvList"):
        assert not re.search(rf"export\s+function\s+{retired}\b", text), f"{retired} should be retired"
    for sym in ("createRobot3dHost", "createTelemetryChartHost", "renderPanelKvList"):
        assert re.search(rf"export\s+function\s+{sym}\b", text), f"missing export {sym}"
    assert not INNER_HTML.search(text), f"{COCKPIT_HOSTS} uses innerHTML"


def test_arm_incident_clear_exports_pure_dom_only() -> None:
    text = (REPO / ARM_INCIDENT_CLEAR).read_text(encoding="utf-8")
    assert re.search(r"export\s+function\s+renderIncidentClearBody\b", text)
    assert re.search(r"export\s+function\s+clearIncidentClearBody\b", text)
    assert not re.search(r"export\s+function\s+IncidentClearBody\b", text)
    assert not INNER_HTML.search(text), f"{ARM_INCIDENT_CLEAR} uses innerHTML"


def test_dead_preact_runtime_files_are_deleted() -> None:
    still_present = [rel for rel in DEAD_FILES if (REPO / rel).exists()]
    assert not still_present, f"dead Preact runtime/bridge files still exist: {still_present}"
