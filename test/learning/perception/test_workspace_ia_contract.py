"""Contract tests for the Learning 20-page -> 7-workspace IA registry, shell slots, and HTML details caps."""
import ast
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import runpy
import subprocess

ROOT = Path(__file__).resolve().parents[3]
PERCEPTION = ROOT / 'learning/curation/perception'
REVIEW_WEB = PERCEPTION / 'review_app_web'
FLEET_WEB = ROOT / 'applications/fleet/web'

REMAINING_FLEET_PAGES = (
    'installation/install.html',
    'maintenance/maintenance.html',
    'work/policy.html',
    'profile.html',
    'accounts.html',
    'learning.html',
    'login.html',
)

TRACK2_CAPPED_PAGES = frozenset({
    'applications/fleet/web/cell/cell.html',
    'applications/fleet/web/index.html',
    'applications/fleet/web/sitemap/site-map.html',
    'deploy/robot/omx/bench_record.html',
})

PRODUCT_HTML_ROOTS = (
    'applications/calibration',
    'applications/monitoring',
    'applications/world',
    'deploy/robot/omx',
    'learning/curation/perception/review_app_web',
    'middleware/robot_ui',
    'middleware/perception',
    'operations/apps/games',
    'shared/web/component-gallery.html',
    'shared/web/template.html',
)


class _DetailsScan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.count = 0
        self.depth = 0
        self.max_nesting = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'details':
            self.count += 1
            self.max_nesting = max(self.max_nesting, self.depth)
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == 'details':
            self.depth = max(0, self.depth - 1)


def _served_learning_routes():
    routes = {}
    static_text = (PERCEPTION / 'review_static.py').read_text(encoding='utf-8')
    for route, page in re.findall(r"'(/[^']*)'\s*:\s*'([^']+\.html)'", static_text):
        routes[page] = route
    for mod_name in (
        'camera_setup_web.py',
        'canonical_web.py',
        'ladder_web.py',
        'learning_recording_web.py',
        'omx_web.py',
        'vlm_judge_web.py',
    ):
        text = (PERCEPTION / mod_name).read_text(encoding='utf-8')
        for route, page in re.findall(r"'(/[^']*)'\s*:\s*\('([^']+\.html)'", text):
            routes[page] = route
    tasks_text = (PERCEPTION / 'learning_tasks_web.py').read_text(encoding='utf-8')
    for route, page in re.findall(r"'(/[^']*)'\s*:\s*'([^']+\.html)'", tasks_text):
        routes[page] = route
    sim_tree = ast.parse((PERCEPTION / 'sim_web.py').read_text(encoding='utf-8'))
    for node in ast.walk(sim_tree):
        if (isinstance(node, ast.IfExp)
                and isinstance(node.body, ast.Constant)
                and isinstance(node.body.value, str)
                and node.body.value.endswith('.html')
                and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name)
                and node.test.left.id == 'path'
                and node.test.comparators
                and isinstance(node.test.comparators[0], ast.Constant)):
            routes[node.body.value] = node.test.comparators[0].value
    return routes


def test_workspace_ia_maps_all_20_pages_into_7_workspaces():
    shell = runpy.run_path(str(PERCEPTION / 'review_shell.py'))
    ia_mod = runpy.run_path(str(PERCEPTION / 'workspace_ia.py'))
    data = json.loads((PERCEPTION / 'workspace_ia.json').read_text(encoding='utf-8'))

    ia_mod['validate_ia'](data, pages=shell['PAGES'])
    assert [ws['id'] for ws in data['workspaces']] == ['W1', 'W2', 'W3', 'W4', 'W5', 'W6', 'W7']

    mapped = [page for ws in data['workspaces'] for page in ws['pages']]
    assert len(mapped) == 20
    assert len(set(mapped)) == 20
    assert set(mapped) == set(shell['PAGES'])

    served = _served_learning_routes()
    assert set(served) == set(shell['PAGES'])
    for ws in data['workspaces']:
        assert ws['primary_route'] in ws['legacy_aliases'].values()
        for page in ws['pages']:
            assert ws['legacy_aliases'][page] == served[page], f'{page}: alias mismatch'
            expected_group = shell['PAGES'][page][0] or 'account'
            assert ws['rail_group'] == expected_group, f'{page}: rail group mismatch'

    assert data['consolidations']['accounts.html'] == '/accounts'
    w7 = next(ws for ws in data['workspaces'] if ws['id'] == 'W7')
    assert w7['consolidation_target'] == '/accounts'
    assert w7['consolidation_note'] == 'topbar data-learning-account-entry on /learning'
    assert 'accounts.html' in w7['pages']


def test_workspace_ia_rejects_orphan_and_duplicate_pages():
    shell = runpy.run_path(str(PERCEPTION / 'review_shell.py'))
    ia_mod = runpy.run_path(str(PERCEPTION / 'workspace_ia.py'))
    base = json.loads((PERCEPTION / 'workspace_ia.json').read_text(encoding='utf-8'))

    orphan = json.loads(json.dumps(base))
    orphan['workspaces'][0]['pages'] = []
    orphan['workspaces'][0]['legacy_aliases'] = {}
    try:
        ia_mod['validate_ia'](orphan, pages=shell['PAGES'])
    except ValueError:
        pass
    else:
        raise AssertionError('validate_ia must reject missing/orphan pages')

    dup = json.loads(json.dumps(base))
    dup['workspaces'][1]['pages'].append('learning.html')
    dup['workspaces'][1]['legacy_aliases']['learning.html'] = '/learning'
    try:
        ia_mod['validate_ia'](dup, pages=shell['PAGES'])
    except ValueError:
        pass
    else:
        raise AssertionError('validate_ia must reject duplicate pages')


def test_shell_slot_contracts_are_clean():
    review_shell = runpy.run_path(str(PERCEPTION / 'review_shell.py'))
    fleet_components = runpy.run_path(str(FLEET_WEB / 'shared/fleet_components.py'))
    assert review_shell['check'](REVIEW_WEB) == []
    assert fleet_components['check'](FLEET_WEB) == []


def test_remaining_fleet_pages_cap_details_and_have_zero_nesting():
    for rel in REMAINING_FLEET_PAGES:
        scan = _DetailsScan()
        scan.feed((FLEET_WEB / rel).read_text(encoding='utf-8'))
        assert scan.count <= 8, f'{rel}: <details> count {scan.count} > 8'
        assert scan.max_nesting == 0, f'{rel}: nested <details> depth {scan.max_nesting} > 0'


_EXCLUDED_HTML_PARTS = frozenset({'test', 'vendor', 'node_modules'})


def _tracked_product_html_surfaces():
    tracked = subprocess.check_output(
        ['git', '-C', str(ROOT), 'ls-files', '--', *PRODUCT_HTML_ROOTS],
        text=True,
        encoding='utf-8',
    ).splitlines()
    return sorted(
        rel for rel in tracked
        if rel.endswith('.html')
        and not (_EXCLUDED_HTML_PARTS & set(Path(rel).parts))
        and rel not in TRACK2_CAPPED_PAGES
    )


def test_all_other_product_html_surfaces_cap_details_and_have_zero_nesting():
    surfaces = _tracked_product_html_surfaces()
    assert len(surfaces) >= 32, f'expected >= 32 remaining product HTML surfaces, got {len(surfaces)}'
    fleet_checked = {f'applications/fleet/web/{rel}' for rel in REMAINING_FLEET_PAGES}
    all_product = {
        rel for rel in subprocess.check_output(
            ['git', '-C', str(ROOT), 'ls-files', '--',
             'applications', 'deploy', 'learning', 'middleware', 'operations', 'shared'],
            text=True, encoding='utf-8',
        ).splitlines()
        if rel.endswith('.html') and not (_EXCLUDED_HTML_PARTS & set(Path(rel).parts))
    }
    uncovered = sorted(all_product - set(surfaces) - fleet_checked - TRACK2_CAPPED_PAGES)
    assert not uncovered, f'uncovered tracked product HTML surfaces: {uncovered}'
    for rel in surfaces:
        scan = _DetailsScan()
        scan.feed((ROOT / rel).read_text(encoding='utf-8'))
        assert scan.count <= 8, f'{rel}: <details> count {scan.count} > 8'
        assert scan.max_nesting == 0, f'{rel}: nested <details> depth {scan.max_nesting} > 0'
