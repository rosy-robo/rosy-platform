#!/usr/bin/env python3
"""Rewrite legacy /common/{tokens,components,...}.css and ui.js HTML links to /common/rosy-ds/*."""

from __future__ import annotations

import argparse
import difflib
from pathlib import Path
import re
import sys

TOKENS_CSS = "tokens.css"
ROSY_TOKENS_CSS = "rosy-ds/rosy-tokens.css"
ROSY_UI_CSS = "rosy-ds/rosy-ui.css"
ROSY_UI_JS = "rosy-ds/rosy-ui.js"
LEGACY_UI_CSS = frozenset({
    "components.css",
    "component-controls.css",
    "stage-strip.css",
    "readout-strip.css",
    "task-chooser.css",
    "app-shell.css",
})

_COMMENT_SPLIT = re.compile(r"(<!--.*?-->)", re.S)
_LINK_RE = re.compile(
    r"""<link\b[^>]*\bhref=(?P<q>["'])(?P<prefix>\./|/)common/(?P<asset>[^"']+)(?P=q)[^>]*>""",
    re.I,
)
_REL_STYLESHEET_RE = re.compile(r"""\brel\s*=\s*(?:"stylesheet"|'stylesheet'|stylesheet\b)""", re.I)
_SKIP_DIR_PARTS = frozenset({"test", "node_modules", "build", "install", ".worktrees", ".git"})
_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bsrc=(?P<q>["'])(?P<prefix>\./|/)common/(?P<asset>[^"']+)(?P=q)[^>]*>\s*</script>""",
    re.I,
)
_TOKENS_THEME_RE = re.compile(
    r"""<link\b[^>]*\bhref=(?P<q>["'])(?P<prefix>\./|/)common/rosy-ds/rosy-tokens\.css(?:\?[^"']*)?(?P=q)[^>]*>"""
    r"""\s*<script\b[^>]*\bsrc=(?P<q2>["'])(?P=prefix)common/theme\.js(?:\?[^"']*)?(?P=q2)[^>]*>\s*</script>""",
    re.I,
)


def _strip_span_or_line(text: str, start: int, end: int) -> tuple[str, int]:
    """Remove [start:end], or the whole line if only whitespace surrounds it on that line."""
    line_start = text.rfind("\n", 0, start) + 1
    nl = text.find("\n", end)
    line_end = len(text) if nl == -1 else nl + 1
    before = text[line_start:start]
    after = text[end:line_end]
    if re.fullmatch(r"[ \t]*", before) and re.fullmatch(r"[ \t]*(?:\r?\n)?", after):
        return text[:line_start] + text[line_end:], line_start
    return text[:start] + text[end:], start


def _rewrite_segment(segment: str, state: dict[str, bool]) -> str:
    out = segment
    pos = 0
    while True:
        m = _LINK_RE.search(out, pos)
        if not m:
            break
        asset = m.group("asset").split("?", 1)[0]
        prefix = m.group("prefix")
        if not _REL_STYLESHEET_RE.search(m.group(0)):
            pos = m.end()
        elif asset == TOKENS_CSS:
            replacement = m.group(0).replace(f"{prefix}common/{asset}", f"{prefix}common/{ROSY_TOKENS_CSS}", 1)
            out = out[:m.start()] + replacement + out[m.end():]
            pos = m.start() + len(replacement)
        elif asset in LEGACY_UI_CSS or asset == ROSY_UI_CSS:
            if not state["seen_ui_css"]:
                state["seen_ui_css"] = True
                replacement = m.group(0).replace(f"{prefix}common/{asset}", f"{prefix}common/{ROSY_UI_CSS}", 1)
                out = out[:m.start()] + replacement + out[m.end():]
                pos = m.start() + len(replacement)
            else:
                out, pos = _strip_span_or_line(out, m.start(), m.end())
        else:
            pos = m.end()

    pos = 0
    while True:
        m = _SCRIPT_RE.search(out, pos)
        if not m:
            break
        asset = m.group("asset").split("?", 1)[0]
        prefix = m.group("prefix")
        if asset == "ui.js" or asset == ROSY_UI_JS:
            if not state["seen_ui_js"]:
                state["seen_ui_js"] = True
                replacement = m.group(0).replace(f"{prefix}common/{asset}", f"{prefix}common/{ROSY_UI_JS}", 1)
                out = out[:m.start()] + replacement + out[m.end():]
                pos = m.start() + len(replacement)
            else:
                out, pos = _strip_span_or_line(out, m.start(), m.end())
        else:
            pos = m.end()
    return out


def _ensure_theme_after_tokens(html: str) -> str:
    parts = _COMMENT_SPLIT.split(html)
    non_comment = "".join(parts[0::2])
    if _TOKENS_THEME_RE.search(non_comment):
        return html

    theme_tag = None
    for idx in range(0, len(parts), 2):
        for m in _SCRIPT_RE.finditer(parts[idx]):
            if m.group("asset").split("?", 1)[0] == "theme.js":
                theme_tag = m.group(0)
                parts[idx], _ = _strip_span_or_line(parts[idx], m.start(), m.end())
                break
        if theme_tag is not None:
            break
    if theme_tag is None:
        return html

    for idx in range(0, len(parts), 2):
        for m in _LINK_RE.finditer(parts[idx]):
            if m.group("asset").split("?", 1)[0] == ROSY_TOKENS_CSS:
                seg = parts[idx]
                line_start = seg.rfind("\n", 0, m.start()) + 1
                indent_match = re.match(r"[ \t]*", seg[line_start:m.start()])
                indent = indent_match.group(0) if indent_match else ""
                eol = "\r\n" if "\r\n" in html else "\n"
                nl = seg.find("\n", m.end())
                sep = f"{eol}{indent}" if nl != -1 and re.fullmatch(r"[ \t]*\r?", seg[m.end():nl]) else ""
                parts[idx] = seg[:m.end()] + sep + theme_tag + seg[m.end():]
                return "".join(parts)
    return html


def cutover_html(html: str) -> str:
    """Deterministically rewrite legacy shared DS links in an HTML document to /common/rosy-ds/*."""
    parts = _COMMENT_SPLIT.split(html)
    state = {"seen_ui_css": False, "seen_ui_js": False}
    for idx in range(0, len(parts), 2):
        parts[idx] = _rewrite_segment(parts[idx], state)
    return _ensure_theme_after_tokens("".join(parts))


def needs_cutover(html: str) -> bool:
    return cutover_html(html) != html


def _iter_html_files(targets: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in targets:
        path = Path(raw)
        if path.is_symlink():
            continue
        if path.is_dir():
            root_resolved = path.resolve()
            files.extend(
                sorted(
                    p for p in path.rglob("*.html")
                    if not p.is_symlink()
                    and p.is_file()
                    and not (_SKIP_DIR_PARTS & set(p.relative_to(path).parts))
                    and p.resolve().is_relative_to(root_resolved)
                )
            )
        elif path.is_file():
            if path.suffix.lower() == ".html":
                files.append(path)
        else:
            raise FileNotFoundError(f"Target not found: {raw}")
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cut over legacy /common/ DS HTML links to /common/rosy-ds/*. Exits 2 if no eligible HTML files are found."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Exit 1 if any target file still needs cutover.")
    mode.add_argument("--dry-run", action="store_true", help="Print unified diffs without modifying files.")
    mode.add_argument("--apply", action="store_true", help="Rewrite target files in place.")
    parser.add_argument("paths", nargs="+", help="HTML files or directories to process.")
    args = parser.parse_args(argv)

    html_files = _iter_html_files(args.paths)
    if not html_files:
        print("cutover_ds_links.py: no eligible HTML files found", file=sys.stderr)
        return 2

    check_mode = args.check or not (args.dry_run or args.apply)
    dirty: list[Path] = []
    for path in html_files:
        original = path.read_bytes().decode("utf-8")
        updated = cutover_html(original)
        if updated == original:
            continue
        dirty.append(path)
        if args.dry_run:
            diff = difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=str(path),
                tofile=f"{path} (rosy-ds)",
            )
            sys.stdout.writelines(diff)
        elif args.apply:
            path.write_bytes(updated.encode("utf-8"))
            print(f"updated: {path}")
        else:
            print(f"needs cutover: {path}")

    if check_mode and dirty:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
