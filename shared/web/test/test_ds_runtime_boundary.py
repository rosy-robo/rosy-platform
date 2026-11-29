"""D-1091 Shift 1 boundary and /common/rosy-ds/* cutover contract tests."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

WEB = Path(__file__).resolve().parents[1]
REPO = WEB.parents[1]
MANIFEST_PATH = WEB / "rosy-runtime" / "runtime-manifest.json"
TOOLS_DIR = WEB / "tools"

for _p in (str(Path(__file__).resolve().parent), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cutover_ds_links  # noqa: E402
import surface_registry as registry  # noqa: E402
import test_shared_controls  # noqa: E402
import test_stop_always_live  # noqa: E402

_JS_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_IMPORT_SPEC = re.compile(
    r"""(?:import\s+(?:[^;]*?\s+from\s+)?|export\s+[^;]*?\s+from\s+|@import\s+)["']([^"']+)["']"""
)


def _tracked_shared_web_modules() -> set[str]:
    proc = subprocess.run(
        ["git", "ls-files", "shared/web/*.js", "shared/web/*.css"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return {
        Path(line).name
        for line in proc.stdout.splitlines()
        if line.strip() and Path(line).parent == Path("shared/web")
    }


def _load_manifest() -> dict[str, list[str]]:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return {
        key: list(data[key])
        for key in ("ds_core", "ds_compat_shim", "runtime_domain")
    }


def _strip_comments(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    pattern = _CSS_COMMENT if path.suffix == ".css" else _JS_COMMENT
    return pattern.sub("", text)


def test_manifest_classifies_all_shared_web_modules_without_overlap_or_drift():
    tracked = _tracked_shared_web_modules()
    manifest = _load_manifest()

    ds_core = set(manifest["ds_core"])
    ds_shim = set(manifest["ds_compat_shim"])
    runtime = set(manifest["runtime_domain"])

    assert len(manifest["ds_core"]) == len(ds_core), "duplicate entries in ds_core"
    assert len(manifest["ds_compat_shim"]) == len(ds_shim), "duplicate entries in ds_compat_shim"
    assert len(manifest["runtime_domain"]) == len(runtime), "duplicate entries in runtime_domain"

    assert not (ds_core & ds_shim), f"ds_core/ds_compat_shim overlap: {sorted(ds_core & ds_shim)}"
    assert not (ds_core & runtime), f"ds_core/runtime_domain overlap: {sorted(ds_core & runtime)}"
    assert not (ds_shim & runtime), f"ds_compat_shim/runtime_domain overlap: {sorted(ds_shim & runtime)}"

    classified = ds_core | ds_shim | runtime
    unclassified = sorted(tracked - classified)
    stale = sorted(classified - tracked)
    assert not unclassified, f"unclassified shared/web/*.{{js,css}}: {unclassified}"
    assert not stale, f"stale manifest entries: {stale}"


def test_ds_core_has_zero_dependencies_on_runtime_domain():
    manifest = _load_manifest()
    runtime = set(manifest["runtime_domain"])
    ds_modules = sorted(set(manifest["ds_core"]) | set(manifest["ds_compat_shim"]))

    violations: list[str] = []
    for name in ds_modules:
        code = _strip_comments(WEB / name)
        for spec in _IMPORT_SPEC.findall(code):
            target = spec.rsplit("/", 1)[-1]
            if target in runtime:
                violations.append(f"{name} imports runtime_domain module {spec}")
        for rt_name in sorted(runtime):
            if rt_name in code:
                violations.append(f"{name} references runtime_domain module {rt_name}")
    assert not violations, violations


def test_cutover_ds_links_rewrites_slash_prefix_preserving_theme_and_domain_css():
    legacy = (
        '<!doctype html>\n'
        '<html lang="ko"><head>\n'
        '  <link rel="icon" type="image/svg+xml" href="/common/brand/platform.svg">\n'
        '  <link rel="stylesheet" href="/common/tokens.css">\n'
        '  <script src="/common/theme.js"></script>\n'
        '  <link rel="stylesheet" href="/common/components.css">\n'
        '  <link rel="stylesheet" href="/common/component-controls.css">\n'
        '  <link rel="stylesheet" href="/common/stage-strip.css">\n'
        '  <link rel="stylesheet" href="/common/readout-strip.css">\n'
        '  <link rel="stylesheet" href="/common/task-chooser.css">\n'
        '  <link rel="stylesheet" href="/common/motor-health.css">\n'
        '  <link rel="stylesheet" href="/common/app-shell.css">\n'
        '  <link rel="stylesheet" href="/styles.css">\n'
        '  <script type="module" src="/common/ui.js"></script>\n'
        '</head><body></body></html>\n'
    )
    converted = cutover_ds_links.cutover_html(legacy)

    assert '<link rel="stylesheet" href="/common/rosy-ds/rosy-tokens.css">' in converted
    assert '<link rel="stylesheet" href="/common/rosy-ds/rosy-ui.css">' in converted
    assert converted.count('/common/rosy-ds/rosy-ui.css') == 1
    assert '<script type="module" src="/common/rosy-ds/rosy-ui.js"></script>' in converted
    assert '<link rel="stylesheet" href="/common/motor-health.css">' in converted
    assert '<link rel="stylesheet" href="/styles.css">' in converted
    for removed in (
        "/common/tokens.css",
        "/common/components.css",
        "/common/component-controls.css",
        "/common/stage-strip.css",
        "/common/readout-strip.css",
        "/common/task-chooser.css",
        "/common/app-shell.css",
        "/common/ui.js",
    ):
        assert removed not in converted, f"legacy link remained: {removed}"
    assert registry._THEME_JS.search(converted), "theme.js must stay right after rosy-tokens.css"
    assert cutover_ds_links.cutover_html(converted) == converted, "cutover must be idempotent"
    assert not cutover_ds_links.needs_cutover(converted)


def test_cutover_ds_links_preserves_dot_slash_prefix_and_reorders_misplaced_theme_js():
    legacy = (
        '<html><head>'
        '<link rel="stylesheet" href="./common/tokens.css">'
        '<link rel="stylesheet" href="./common/components.css">'
        '<link rel="stylesheet" href="./common/app-shell.css">'
        '<script src="./common/theme.js"></script>'
        '<script type="module" src="./common/ui.js"></script>'
        '</head></html>'
    )
    converted = cutover_ds_links.cutover_html(legacy)

    assert "./common/rosy-ds/rosy-tokens.css" in converted
    assert "./common/rosy-ds/rosy-ui.css" in converted
    assert "./common/rosy-ds/rosy-ui.js" in converted
    assert registry._THEME_JS.search(converted)
    assert cutover_ds_links.cutover_html(converted) == converted


def test_cutover_ds_links_cli_check_dry_run_and_apply():
    sample = (
        '<!doctype html><html lang="ko"><head>'
        '<link rel="stylesheet" href="/common/tokens.css">'
        '<script src="/common/theme.js"></script>'
        '<link rel="stylesheet" href="/common/components.css">'
        '<script type="module" src="/common/ui.js"></script>'
        '</head></html>\n'
    )
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "index.html"
        page.write_text(sample, encoding="utf-8")

        assert cutover_ds_links.main(["--check", str(page)]) == 1
        assert cutover_ds_links.main(["--dry-run", str(page)]) == 0
        assert page.read_text(encoding="utf-8") == sample

        assert cutover_ds_links.main(["--apply", str(page)]) == 0
        applied = page.read_text(encoding="utf-8")
        assert "/common/rosy-ds/rosy-tokens.css" in applied
        assert "/common/rosy-ds/rosy-ui.css" in applied
        assert "/common/rosy-ds/rosy-ui.js" in applied
        assert cutover_ds_links.main(["--check", str(page)]) == 0
        assert cutover_ds_links.main(["--apply", str(page)]) == 0
        assert page.read_text(encoding="utf-8") == applied


def test_html_gates_accept_both_legacy_and_rosy_ds_links():
    for prefix in ("/", "./"):
        for token_path in ("common/tokens.css", "common/rosy-ds/rosy-tokens.css"):
            ok = f'<link rel="stylesheet" href="{prefix}{token_path}"><script src="{prefix}common/theme.js"></script>'
            assert registry._THEME_JS.search(ok), ok
            assert not registry._THEME_JS.search(f'<link rel="stylesheet" href="{prefix}{token_path}">'), "missing theme.js must fail"
            assert not registry._THEME_JS.search(ok.replace(f'src="{prefix}', 'src="../'))

        for ui_path in ("common/ui.js", "common/rosy-ds/rosy-ui.js"):
            markup = f'<script type="module" src="{prefix}{ui_path}"></script>'
            assert test_shared_controls.loads_shared_ui(Path("index.html"), markup)

    assert "src=\"/common/rosy-ds/rosy-ui.js\"" in test_stop_always_live.UI_SCRIPTS
    assert any(s in '<script type="module" src="/common/rosy-ds/rosy-ui.js"></script>' for s in test_stop_always_live.UI_SCRIPTS)
