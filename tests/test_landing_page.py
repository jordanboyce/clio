"""The project's website is docs/*.html, one file a page, each naming others.

Its screenshots are the README's, which scripts/screenshots.py rewrites and
could rename, so every file a page names is checked here. So is what it loads
from elsewhere, which is nothing: the fonts are beside it, under landing/.
"""

import re

import pytest

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

DOCS = Path(__file__).resolve().parent.parent / "docs"
PAGES = sorted(DOCS.glob("*.html"))


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        # Addresses the browser fetches to draw the page. A link a visitor
        # follows is not one of them.
        self.loads = []
        self.ids = set()
        self.references = []  # ids another element points at

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        for name in ("aria-controls", "aria-labelledby", "data-src", "data-copy"):
            if a.get(name):
                self.references.append(a[name])
        if tag in ("img", "script") and a.get("src"):
            self.loads.append(a["src"])
        if tag == "source" and a.get("srcset"):
            self.loads.extend(part.split()[0] for part in a["srcset"].split(","))
        if tag == "link" and a.get("href"):
            self.loads.append(a["href"])
        if tag == "a" and a.get("href", "").startswith("#"):
            self.references.append(a["href"][1:])


def _page(page: Path) -> _Page:
    text = page.read_text(encoding="utf-8")
    parser = _Page()
    parser.feed(text)
    # What the stylesheet fetches: the fonts.
    parser.loads.extend(m.strip("'\"") for m in re.findall(r"url\(([^)]+)\)", text))
    return parser


@pytest.mark.parametrize("path", PAGES, ids=lambda p: p.name)
def test_every_file_the_page_names_exists(path):
    local = [u for u in _page(path).loads if not urlparse(u).netloc]
    assert local, f"{path.name} names no local files"
    missing = [u for u in local if not (DOCS / u).is_file()]
    assert not missing, f"docs/{path.name} names files that are not in docs/: {missing}"


@pytest.mark.parametrize("path", PAGES, ids=lambda p: p.name)
def test_the_page_loads_nothing_from_another_site(path):
    page = _page(path)
    assert any(u.endswith(".woff2") for u in page.loads), f"{path.name} names no fonts"
    elsewhere = sorted(u for u in page.loads if urlparse(u).netloc or u.startswith("//"))
    assert not elsewhere, f"docs/{path.name} loads from another site: {elsewhere}"


@pytest.mark.parametrize("path", PAGES, ids=lambda p: p.name)
def test_every_tab_and_marker_points_at_something(path):
    page = _page(path)
    dangling = sorted(set(page.references) - page.ids)
    assert not dangling, f"docs/{path.name} points at ids that do not exist: {dangling}"


def test_the_site_has_its_pages():
    assert {p.name for p in PAGES} >= {"index.html", "research.html"}
