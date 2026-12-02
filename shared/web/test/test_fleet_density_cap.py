"""Fleet HTML disclosure density cap gates (`<details> <= 8`, `nesting == 0`)."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FLEET_SURFACES = (
    "applications/fleet/web/cell/cell.html",
    "applications/fleet/web/index.html",
    "applications/fleet/web/sitemap/site-map.html",
)
MAX_DETAILS = 8


class _DetailsCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.count = 0
        self.depth = 0
        self.max_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() == "details":
            self.count += 1
            self.depth += 1
            self.max_depth = max(self.max_depth, self.depth)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "details":
            self.depth -= 1


def details_metrics(path: Path) -> tuple[int, int, int]:
    """Return `(count, nesting, unclosed_depth)` for `<details>` in an HTML file."""
    parser = _DetailsCounter()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    nesting = max(0, parser.max_depth - 1)
    return parser.count, nesting, parser.depth


def test_fleet_surfaces_stay_within_details_cap_and_flat() -> None:
    for rel in FLEET_SURFACES:
        count, nesting, depth = details_metrics(ROOT / rel)
        assert depth == 0, f"{rel}: unbalanced <details> tags (depth={depth})"
        assert nesting == 0, f"{rel}: nested <details> detected (nesting={nesting})"
        assert count <= MAX_DETAILS, f"{rel}: <details> count {count} exceeds cap {MAX_DETAILS}"
