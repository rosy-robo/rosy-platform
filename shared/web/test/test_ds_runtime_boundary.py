"""D-1091 Shift 1 boundary and /common/rosy-ds/* cutover contract tests."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest import mock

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
        for key in ("ds_core", "ds_compat_shim", "runtime_domain", "optional_retired_files")
    }


def _strip_comments(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    pattern = _CSS_COMMENT if path.suffix == ".css" else _JS_COMMENT
    return pattern.sub("", text)


def _assert_manifest_boundary(tracked: set[str], manifest: dict[str, list[str]]) -> None:
    ds_core = set(manifest["ds_core"])
    ds_shim = set(manifest["ds_compat_shim"])
    runtime = set(manifest["runtime_domain"])
    optional = set(manifest["optional_retired_files"])

    assert len(manifest["ds_core"]) == len(ds_core), "duplicate entries in ds_core"
    assert len(manifest["ds_compat_shim"]) == len(ds_shim), "duplicate entries in ds_compat_shim"
    assert len(manifest["runtime_domain"]) == len(runtime), "duplicate entries in runtime_domain"
    assert len(manifest["optional_retired_files"]) == len(optional), (
        "duplicate entries in optional_retired_files"
    )
    assert optional <= runtime, (
        f"optional_retired_files must be subset of runtime_domain: {sorted(optional - runtime)}"
    )

    assert not (ds_core & ds_shim), f"ds_core/ds_compat_shim overlap: {sorted(ds_core & ds_shim)}"
    assert not (ds_core & runtime), f"ds_core/runtime_domain overlap: {sorted(ds_core & runtime)}"
    assert not (ds_shim & runtime), f"ds_compat_shim/runtime_domain overlap: {sorted(ds_shim & runtime)}"

    classified = ds_core | ds_shim | runtime
    unclassified = sorted(tracked - classified)
    stale = sorted(classified - tracked - optional)
    assert not unclassified, f"unclassified shared/web/*.{{js,css}}: {unclassified}"
    assert not stale, f"stale manifest entries: {stale}"


def test_manifest_classifies_all_shared_web_modules_without_overlap_or_drift():
    _assert_manifest_boundary(_tracked_shared_web_modules(), _load_manifest())


def test_manifest_tolerates_optional_retired_files_only_when_declared():
    tracked = _tracked_shared_web_modules()
    manifest = _load_manifest()

    # Post-v2-preact-retire simulation: preact-ui.js deleted from disk/git.
    _assert_manifest_boundary(tracked - {"preact-ui.js"}, manifest)

    # Synthetic retired file passes only when declared in both runtime_domain & optional_retired_files.
    with_synthetic = {
        **manifest,
        "runtime_domain": [*manifest["runtime_domain"], "retired-synthetic.js"],
        "optional_retired_files": [*manifest["optional_retired_files"], "retired-synthetic.js"],
    }
    _assert_manifest_boundary(tracked, with_synthetic)

    # Removing an optional_retired_files entry makes its absence fail as stale.
    without_optional = {**manifest, "optional_retired_files": []}
    try:
        _assert_manifest_boundary(tracked - {"preact-ui.js"}, without_optional)
    except AssertionError as exc:
        assert "stale manifest entries" in str(exc)
    else:
        raise AssertionError("expected stale manifest error when optional_retired_files is empty")


def test_ds_core_has_zero_dependencies_on_runtime_domain():
    manifest = _load_manifest()
    runtime = set(manifest["runtime_domain"])
    ds_modules = sorted(set(manifest["ds_core"]) | set(manifest["ds_compat_shim"]))
    targets: list[tuple[str, Path]] = [(name, WEB / name) for name in ds_modules]
    canonical_js = WEB / "rosy-ds" / "rosy-ui.js"
    if canonical_js.is_file():
        targets.append(("rosy-ds/rosy-ui.js", canonical_js))

    violations: list[str] = []
    for name, path in targets:
        code = _strip_comments(path)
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


_TOKEN_LINK_REFS = (
    "/common/tokens.css",
    "./common/tokens.css",
    "/common/rosy-ds/rosy-tokens.css",
    "./common/rosy-ds/rosy-tokens.css",
)


def _tracked_product_token_pages() -> list[tuple[Path, str]]:
    proc = subprocess.run(
        [
            "git",
            "ls-files",
            "--",
            "applications/",
            "middleware/",
            "operations/",
            "learning/",
            "deploy/",
            "shared/",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    pages: list[tuple[Path, str]] = []
    for rel in sorted(proc.stdout.splitlines()):
        if not rel.endswith(".html"):
            continue
        rel_path = Path(rel)
        if {"test", "vendor"} & set(rel_path.parts):
            continue
        page = REPO / rel_path
        text = page.read_text(encoding="utf-8")
        if any(ref in text for ref in _TOKEN_LINK_REFS):
            pages.append((page, text))
    return pages


def _domain_stylesheets(html: str) -> list[str]:
    stripped = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    ds_css = {
        cutover_ds_links.TOKENS_CSS,
        *cutover_ds_links.LEGACY_UI_CSS,
        cutover_ds_links.ROSY_TOKENS_CSS,
        cutover_ds_links.ROSY_UI_CSS,
    }
    hrefs: list[str] = []
    for tag in re.findall(r"<link\b[^>]*>", stripped, re.I):
        if not cutover_ds_links._REL_STYLESHEET_RE.search(tag):
            continue
        match = re.search(r'\bhref=(["\'])([^"\']+)\1', tag, re.I)
        if not match:
            continue
        href = match.group(2)
        href_path = href.split("?", 1)[0]
        if any(href_path == f"{prefix}common/{name}" for prefix in ("/", "./") for name in ds_css):
            continue
        hrefs.append(href)
    return hrefs


_LEGACY_CUTOVER_ASSETS = frozenset({
    cutover_ds_links.TOKENS_CSS,
    *cutover_ds_links.LEGACY_UI_CSS,
    "ui.js",
})
_LEGACY_ASSET_REF_RE = re.compile(
    r"""<(?:link|script)\b[^>]*\b(?:href|src)=(["'])[^"']*common/("""
    + "|".join(re.escape(name) for name in sorted(_LEGACY_CUTOVER_ASSETS))
    + r""")(?:\?[^"']*)?\1""",
    re.I,
)


def _common_link_and_script_assets(html: str) -> tuple[set[str], set[str]]:
    stripped = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    links = {
        m.group("asset").split("?", 1)[0]
        for m in cutover_ds_links._LINK_RE.finditer(stripped)
        if cutover_ds_links._REL_STYLESHEET_RE.search(m.group(0))
    }
    scripts = {m.group("asset").split("?", 1)[0] for m in cutover_ds_links._SCRIPT_RE.finditer(stripped)}
    return links, scripts


def _assert_cutover_page_gates(page: Path, original: str, rel: str) -> str:
    orig_stripped = re.sub(r"<!--.*?-->", "", original, flags=re.S)
    orig_links, orig_scripts = _common_link_and_script_assets(original)
    if (orig_links & {cutover_ds_links.ROSY_TOKENS_CSS, cutover_ds_links.ROSY_UI_CSS}) or (
        cutover_ds_links.ROSY_UI_JS in orig_scripts
    ):
        mixed = [asset for _, asset in _LEGACY_ASSET_REF_RE.findall(orig_stripped)]
        assert not mixed, f"{rel}: canonical page mixes legacy DS links: {mixed}"

    transformed = cutover_ds_links.cutover_html(original)

    assert cutover_ds_links.cutover_html(transformed) == transformed, f"{rel}: cutover not idempotent"

    trans_stripped = re.sub(r"<!--.*?-->", "", transformed, flags=re.S)
    remnants = [asset for _, asset in _LEGACY_ASSET_REF_RE.findall(trans_stripped)]
    assert not remnants, f"{rel}: legacy DS links remained after cutover: {remnants}"

    trans_links, trans_scripts = _common_link_and_script_assets(transformed)
    assert cutover_ds_links.ROSY_TOKENS_CSS in trans_links, (
        f"{rel}: {cutover_ds_links.ROSY_TOKENS_CSS} missing after cutover"
    )
    if orig_links & (cutover_ds_links.LEGACY_UI_CSS | {cutover_ds_links.ROSY_UI_CSS}):
        assert cutover_ds_links.ROSY_UI_CSS in trans_links, (
            f"{rel}: {cutover_ds_links.ROSY_UI_CSS} missing after cutover"
        )
    expects_ui_js = bool(orig_scripts & {"ui.js", cutover_ds_links.ROSY_UI_JS})
    if expects_ui_js:
        assert cutover_ds_links.ROSY_UI_JS in trans_scripts, (
            f"{rel}: {cutover_ds_links.ROSY_UI_JS} missing after cutover"
        )

    if not re.search(r"\bdata-theme-pin\b", original, re.I):
        assert registry._THEME_JS.search(transformed), f"{rel}: _THEME_JS failed after cutover"

    if expects_ui_js:
        assert test_shared_controls.loads_shared_ui(page, transformed), (
            f"{rel}: loads_shared_ui failed after cutover"
        )
        normalized_scripts = re.sub(r'(\bsrc=["\'][^"?\']+)\?[^"\']*(["\'])', r"\1\2", transformed)
        assert any(script in normalized_scripts for script in test_stop_always_live.UI_SCRIPTS), (
            f"{rel}: UI_SCRIPTS did not match after cutover"
        )

    for href in _domain_stylesheets(original):
        assert href in transformed, f"{rel}: domain stylesheet dropped after cutover: {href}"

    return transformed


def test_cutover_dry_run_on_all_tracked_product_html_preserves_all_link_gates():
    pages = _tracked_product_token_pages()
    assert len(pages) >= 40, (
        f"expected >= 40 tracked product HTML pages linking tokens.css or rosy-tokens.css, got {len(pages)}"
    )

    for page, original in pages:
        rel = page.relative_to(REPO).as_posix()
        converted = _assert_cutover_page_gates(page, original, rel)
        # Re-run gate checks against canonical already-cutover HTML (post-cutover parity).
        _assert_cutover_page_gates(page, converted, f"{rel} (already-cutover)")


def test_cutover_rejects_partial_canonical_and_legacy_mix():
    cases = (
        (
            "rosy-ui.css",
            '<link rel="stylesheet" href="/common/tokens.css">'
            '<script src="/common/theme.js"></script>'
            '<link rel="stylesheet" href="/common/rosy-ds/rosy-ui.css">'
            '<script type="module" src="/common/ui.js"></script>',
        ),
        (
            "rosy-ui.css?v=1",
            '<link rel="stylesheet" href="/common/tokens.css">'
            '<script src="/common/theme.js"></script>'
            '<link rel="stylesheet" href="/common/rosy-ds/rosy-ui.css?v=1">'
            '<script type="module" src="/common/ui.js"></script>',
        ),
        (
            "rosy-tokens.css?v=1",
            '<link rel="stylesheet" href="/common/rosy-ds/rosy-tokens.css?v=1">'
            '<script src="/common/theme.js"></script>'
            '<link rel="stylesheet" href="/common/components.css">'
            '<script type="module" src="/common/ui.js"></script>',
        ),
        (
            "rosy-ui.js?v=1",
            '<link rel="stylesheet" href="/common/tokens.css">'
            '<script src="/common/theme.js"></script>'
            '<link rel="stylesheet" href="/common/components.css">'
            '<script type="module" src="/common/rosy-ds/rosy-ui.js?v=1"></script>',
        ),
    )
    for label, head in cases:
        mixed = f'<!doctype html><html lang="ko"><head>{head}</head></html>\n'
        try:
            _assert_cutover_page_gates(Path("cell.html"), mixed, f"cell.html ({label})")
        except AssertionError as exc:
            assert "mixes legacy DS links" in str(exc)
        else:
            raise AssertionError(f"expected mixed canonical + legacy DS links to fail: {label}")


def test_cutover_directory_scan_ignores_ancestor_skip_names_and_errors_when_empty():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / ".worktrees" / "feature" / "web"
        (root / "test").mkdir(parents=True)
        product = root / "index.html"
        product.write_text('<link rel="stylesheet" href="/common/rosy-ds/rosy-tokens.css">', encoding="utf-8")
        (root / "test" / "fixture.html").write_text('<link rel="stylesheet" href="/common/tokens.css">', encoding="utf-8")
        readme = root / "README.md"
        readme.write_text('<link rel="stylesheet" href="/common/tokens.css">', encoding="utf-8")

        assert cutover_ds_links._iter_html_files([str(root)]) == [product]
        assert cutover_ds_links.main(["--check", str(root)]) == 0
        assert cutover_ds_links.main(["--check", str(readme)]) == 2

        empty_dir = Path(tmp) / "empty"
        empty_dir.mkdir()
        assert cutover_ds_links.main(["--check", str(empty_dir)]) == 2


def test_cutover_rewrites_query_string_legacy_links_and_skips_symlink_roots():
    html = (
        '<!doctype html><html lang="ko"><head>'
        '<link rel="stylesheet" href="/common/tokens.css?v=1">'
        '<script src="/common/theme.js?v=1"></script>'
        '<link rel="stylesheet" href="/common/components.css?v=1">'
        '<script type="module" src="/common/ui.js?v=1"></script>'
        '</head></html>\n'
    )
    assert cutover_ds_links.needs_cutover(html)
    updated = cutover_ds_links.cutover_html(html)
    assert updated == (
        '<!doctype html><html lang="ko"><head>'
        '<link rel="stylesheet" href="/common/rosy-ds/rosy-tokens.css?v=1">'
        '<script src="/common/theme.js?v=1"></script>'
        '<link rel="stylesheet" href="/common/rosy-ds/rosy-ui.css?v=1">'
        '<script type="module" src="/common/rosy-ds/rosy-ui.js?v=1"></script>'
        '</head></html>\n'
    )
    assert not cutover_ds_links.needs_cutover(updated)
    _assert_cutover_page_gates(Path("cell.html"), html, "cell.html (?v=1)")
    _assert_cutover_page_gates(Path("cell.html"), updated, "cell.html (?v=1 already-cutover)")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        (tmp_dir / "index.html").write_text(html, encoding="utf-8")
        with mock.patch.object(Path, "is_symlink", return_value=True):
            assert cutover_ds_links._iter_html_files([str(tmp_dir)]) == []
            assert cutover_ds_links.main(["--check", str(tmp_dir)]) == 2
