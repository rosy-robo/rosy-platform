"""Canonical 7-workspace (W1-W7) IA registry mapping all 20 Learning pages."""
from __future__ import annotations

import argparse
import json
import runpy
from pathlib import Path

WORKSPACE_IA_SCHEMA = 'rosy.learning.workspace-ia/1'
WORKSPACE_IDS = ('W1', 'W2', 'W3', 'W4', 'W5', 'W6', 'W7')
RAIL_GROUPS = ('home', 'catalog', 'review', 'tasks', 'evaluate', 'account')
DEFAULT_IA_PATH = Path(__file__).with_name('workspace_ia.json')
SHELL_PATH = Path(__file__).with_name('review_shell.py')


def _shell_pages(pages=None):
    if pages is not None:
        return dict(pages)
    return dict(runpy.run_path(str(SHELL_PATH))['PAGES'])


def validate_ia(data, pages=None):
    """Validate workspace_ia.json structure, W1-W7 set, and 100% review_shell.PAGES coverage."""
    if not isinstance(data, dict) or data.get('schema') != WORKSPACE_IA_SCHEMA:
        raise ValueError(f'schema must be {WORKSPACE_IA_SCHEMA}')
    consolidations = data.get('consolidations')
    if not isinstance(consolidations, dict) or consolidations.get('accounts.html') != '/accounts':
        raise ValueError('consolidations must map accounts.html to /accounts')
    workspaces = data.get('workspaces')
    if not isinstance(workspaces, list) or [w.get('id') for w in workspaces] != list(WORKSPACE_IDS):
        raise ValueError(f'workspaces must list exact IDs {WORKSPACE_IDS}')

    shell_pages = _shell_pages(pages)
    seen = []
    for ws in workspaces:
        if not isinstance(ws, dict):
            raise ValueError('workspace entry must be an object')
        if not isinstance(ws.get('label'), str) or not ws['label'].strip():
            raise ValueError(f"{ws.get('id')}: label is required")
        route = ws.get('primary_route')
        if not isinstance(route, str) or not route.startswith('/'):
            raise ValueError(f"{ws.get('id')}: primary_route must start with /")
        group = ws.get('rail_group')
        if group not in RAIL_GROUPS:
            raise ValueError(f"{ws.get('id')}: rail_group {group!r} must be in {RAIL_GROUPS}")
        ws_pages = ws.get('pages')
        aliases = ws.get('legacy_aliases')
        if not isinstance(ws_pages, list) or not ws_pages or not all(isinstance(p, str) for p in ws_pages):
            raise ValueError(f"{ws.get('id')}: pages must be a non-empty list of page filenames")
        if not isinstance(aliases, dict) or set(aliases) != set(ws_pages):
            raise ValueError(f"{ws.get('id')}: legacy_aliases must match pages")
        if route not in aliases.values():
            raise ValueError(f"{ws.get('id')}: primary_route {route!r} must match one of its page routes")
        for page in ws_pages:
            if page not in shell_pages:
                raise ValueError(f"{ws.get('id')}: unknown review_shell page {page!r}")
            expected_group = shell_pages[page][0] or 'account'
            if group != expected_group:
                raise ValueError(f"{ws.get('id')}: {page} rail_group {group!r} != {expected_group!r}")
            if not isinstance(aliases[page], str) or not aliases[page].startswith('/'):
                raise ValueError(f"{ws.get('id')}: alias for {page} must start with /")
        if ws['id'] == 'W7':
            if ws.get('consolidation_target') != '/accounts':
                raise ValueError('W7 must declare consolidation_target /accounts')
            if ws.get('consolidation_note') != 'topbar data-learning-account-entry on /learning':
                raise ValueError('W7 must declare consolidation_note')
        seen.extend(ws_pages)

    if len(seen) != len(set(seen)):
        dupes = sorted(p for p in set(seen) if seen.count(p) > 1)
        raise ValueError(f'duplicate page mappings: {dupes}')
    missing = sorted(set(shell_pages) - set(seen))
    if missing:
        raise ValueError(f'unmapped review_shell pages: {missing}')
    return data


def load_ia(path=DEFAULT_IA_PATH, pages=None):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    return validate_ia(data, pages=pages)


def page_to_workspace(data=None):
    ia = load_ia() if data is None else data
    return {page: ws for ws in ia['workspaces'] for page in ws['pages']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    ia = load_ia()
    if args.check:
        return
    print(json.dumps({'workspaces': len(ia['workspaces']), 'pages': len(page_to_workspace(ia))}))


if __name__ == '__main__':
    main()
