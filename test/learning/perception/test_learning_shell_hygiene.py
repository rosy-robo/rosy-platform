"""Landmark, disclosure, and shell-sync hygiene across all Learning HTML pages."""

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[3]
OWNER = ROOT / 'learning/curation/perception'
REVIEW_APP_WEB = OWNER / 'review_app_web'


class _HygieneScan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.details_count = 0
        self.details_depth = 0
        self.max_details_nesting = 0
        self.navs = []
        self._nav_stack = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if tag == 'details':
            self.details_count += 1
            if self.details_depth > 0:
                self.max_details_nesting = max(self.max_details_nesting, self.details_depth)
            self.details_depth += 1
        elif tag == 'nav':
            entry = {
                'line': self.getpos()[0],
                'classes': set((attr_map.get('class') or '').split()),
                'aria_label': (attr_map.get('aria-label') or '').strip(),
                'aria_labelledby': (attr_map.get('aria-labelledby') or '').strip(),
                'page_currents': 0,
            }
            self._nav_stack.append(entry)
            self.navs.append(entry)
        if attr_map.get('aria-current') == 'page' and self._nav_stack:
            self._nav_stack[-1]['page_currents'] += 1

    def handle_endtag(self, tag):
        if tag == 'details' and self.details_depth > 0:
            self.details_depth -= 1
        elif tag == 'nav' and self._nav_stack:
            self._nav_stack.pop()


def scan_document(text: str) -> _HygieneScan:
    scan = _HygieneScan()
    scan.feed(text)
    scan.close()
    return scan


def test_all_learning_pages_keep_shell_sync_and_landmark_hygiene():
    shell = runpy.run_path(str(OWNER / 'review_shell.py'))
    pages = sorted(REVIEW_APP_WEB.glob('*.html'))
    assert len(pages) == 20, [p.name for p in pages]
    assert set(shell['PAGES']) == {p.name for p in pages}
    assert shell['check'](REVIEW_APP_WEB) == []

    for path in pages:
        scan = scan_document(path.read_text(encoding='utf-8'))
        assert scan.details_count <= 8, f'{path.name}: details={scan.details_count}'
        assert scan.max_details_nesting == 0, f'{path.name}: nested details={scan.max_details_nesting}'
        assert scan.navs, f'{path.name}: missing <nav>'

        for nav in scan.navs:
            assert nav['aria_label'] or nav['aria_labelledby'], f"{path.name}:{nav['line']}: unlabeled <nav>"
            assert nav['page_currents'] <= 1, f"{path.name}:{nav['line']}: multiple aria-current='page' in <nav>"

        labels = [nav['aria_label'] for nav in scan.navs if nav['aria_label']]
        duplicates = [label for label, count in Counter(labels).items() if count > 1]
        assert duplicates == [], f'{path.name}: duplicate <nav> aria-label: {duplicates}'

        rail_navs = [nav for nav in scan.navs if 'ui-rail-nav' in nav['classes']]
        assert len(rail_navs) == 1, f'{path.name}: expected 1 rail <nav>, got {len(rail_navs)}'
        assert 'workspace-tabs' in rail_navs[0]['classes'], f'{path.name}: rail <nav> missing workspace-tabs'
        assert rail_navs[0]['aria_label'] == '학습 화면', f"{path.name}: rail aria-label={rail_navs[0]['aria_label']!r}"


def test_hygiene_scan_detects_violations():
    nested = scan_document('<details><summary>a</summary><details><summary>b</summary></details></details>')
    assert nested.details_count == 2 and nested.max_details_nesting == 1

    navs = scan_document(
        '<nav><a href="/" aria-current="page">a</a><a href="/x" aria-current="page">b</a></nav>'
        '<nav aria-label="Menu"></nav><nav aria-label="Menu"></nav>'
    )
    assert navs.navs[0]['aria_label'] == '' and navs.navs[0]['page_currents'] == 2
    assert Counter(n['aria_label'] for n in navs.navs if n['aria_label'])['Menu'] == 2
