"""Build docs/screenshots/social-preview.png, the repository's link preview.

    python scripts/social_preview.py

A 1280x640 card in the landing page's colours and fonts: the mark, the
landing page's headline and a one-line description on the left, and the
answer area of the light Ask screenshot (01-ask-cited-answer.png, from
scripts/screenshots.py) on the right. Run it after retaking that shot.
GitHub takes the file only by hand: Settings, General, Social preview.

Needs Pillow and Playwright (the project's venv has both) and Edge or Chrome.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANDING = ROOT / "docs" / "landing"
SHOT = ROOT / "docs" / "screenshots" / "01-ask-cited-answer.png"
OUT = ROOT / "docs" / "screenshots" / "social-preview.png"

# The question, the cited answer, the source strip and the highlighted
# passage, in the 3200x2000 screenshot's pixels.
CROP = (1290, 250, 2900, 1540)

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: "Bricolage Grotesque"; font-weight: 200 800; src: url({fonts}/bricolage-grotesque-latin-opsz-normal.woff2) format("woff2"); }}
@font-face {{ font-family: "Instrument Sans"; font-weight: 400 700; src: url({fonts}/instrument-sans-latin-wght-normal.woff2) format("woff2"); }}
@font-face {{ font-family: "IBM Plex Mono"; font-weight: 500; src: url({fonts}/ibm-plex-mono-latin-500-normal.woff2) format("woff2"); }}
html, body {{ margin: 0; }}
.card {{ position: relative; width: 1280px; height: 640px; overflow: hidden; color: #F3EEFB;
  background: radial-gradient(70rem 32rem at 95% -20%, #3A2163, transparent 60%) #1F1538; font-family: "Instrument Sans", sans-serif; }}
.left {{ position: absolute; left: 64px; top: 64px; width: 440px; }}
.brand {{ display: flex; align-items: center; gap: 14px; font: 700 30px "Bricolage Grotesque"; letter-spacing: .04em; }}
.brand img {{ width: 52px; height: 52px; }}
.eyebrow {{ margin-top: 56px; font: 500 15px "IBM Plex Mono"; letter-spacing: .08em; text-transform: uppercase; color: #BDB2D8; }}
h1 {{ margin: 18px 0 0; font: 800 76px/0.98 "Bricolage Grotesque"; letter-spacing: -.045em; }}
mark {{ background: #FFDD7A; color: #1C1530; padding: 0 .08em .04em; border-radius: .06em; display: inline-block; line-height: .95; margin-top: .08em; }}
p {{ margin: 28px 0 0; font-size: 22px; line-height: 1.45; color: #BDB2D8; }}
.shot {{ position: absolute; left: 548px; top: 64px; width: 700px; border-radius: 16px; overflow: hidden;
  border: 1px solid #3F3160; box-shadow: 0 30px 60px -20px rgba(0, 0, 0, .6); }}
.shot img {{ display: block; width: 100%; }}
</style></head><body><div class="card">
<div class="left">
  <div class="brand"><img src="{mark}" alt="">CLIO</div>
  <div class="eyebrow">Self-hosted · open source · MIT</div>
  <h1>The record <mark>remembers.</mark></h1>
  <p>A knowledge base with cited, verifiable answers, for people and the AI agents they work with.</p>
</div>
<div class="shot"><img src="{shot}" alt=""></div>
</div></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--channel", default="msedge", help="Playwright browser channel (msedge, chrome)")
    args = ap.parse_args()

    from PIL import Image
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        Image.open(SHOT).crop(CROP).save(tmp / "shot.png")
        (tmp / "card.html").write_text(PAGE.format(
            fonts=(LANDING / "fonts").as_uri(), mark=(LANDING / "clio-mark-dark.png").as_uri(),
            shot=(tmp / "shot.png").as_uri()), encoding="utf-8")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=args.channel, headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 640})
            page.goto((tmp / "card.html").as_uri())
            page.wait_for_timeout(800)  # the fonts
            page.locator(".card").screenshot(path=args.out)
            browser.close()
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
