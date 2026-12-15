"""Build docs/screenshots/social-preview.png (and optionally regulated-preview.png).

    python scripts/social_preview.py          # main repository social card
    python scripts/social_preview.py --all    # main card + regulated-preview.png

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
REGULATED_OUT = ROOT / "docs" / "screenshots" / "regulated-preview.png"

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


REGULATED_PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: "Bricolage Grotesque"; font-weight: 200 800; src: url({fonts}/bricolage-grotesque-latin-opsz-normal.woff2) format("woff2"); }}
@font-face {{ font-family: "Instrument Sans"; font-weight: 400 700; src: url({fonts}/instrument-sans-latin-wght-normal.woff2) format("woff2"); }}
@font-face {{ font-family: "IBM Plex Mono"; font-weight: 500; src: url({fonts}/ibm-plex-mono-latin-500-normal.woff2) format("woff2"); }}
html, body {{ margin: 0; }}
.card {{ position: relative; width: 1280px; height: 640px; overflow: hidden; color: #F3EEFB;
  background: radial-gradient(70rem 32rem at 95% -20%, #3A2163, transparent 60%) #1F1538; font-family: "Instrument Sans", sans-serif; }}
.left {{ position: absolute; left: 60px; top: 56px; width: 470px; }}
.brand {{ display: flex; align-items: center; gap: 14px; font: 700 28px "Bricolage Grotesque"; letter-spacing: .04em; }}
.brand img {{ width: 48px; height: 48px; }}
.eyebrow {{ margin-top: 44px; font: 500 13.5px "IBM Plex Mono"; letter-spacing: .08em; text-transform: uppercase; color: #DDB1F5; }}
h1 {{ margin: 16px 0 0; font: 800 62px/0.98 "Bricolage Grotesque"; letter-spacing: -.042em; }}
mark {{ background: #FFDD7A; color: #1C1530; padding: 0 .1em .04em; border-radius: .06em; display: inline-block; line-height: .96; margin-top: .08em; }}
.sub {{ margin: 22px 0 0; font-size: 20px; line-height: 1.45; color: #C4B9DF; }}
.panel {{ position: absolute; left: 566px; top: 56px; width: 654px; background: #FFFFFF; color: #1C1530;
  border-radius: 16px; border: 1px solid #3F3160; box-shadow: 0 30px 60px -20px rgba(0,0,0,.6); padding: 26px 28px; box-sizing: border-box; }}
.p-eyebrow {{ font: 500 12px "IBM Plex Mono"; letter-spacing: .08em; text-transform: uppercase; color: #7A2FA0; }}
.rank {{ margin-top: 14px; border: 1px solid #DCD6E8; border-left: 5px solid #18794E; border-radius: 10px; padding: 14px 16px; background: #F5F3F9; }}
.rank.old {{ border-left-color: #9A5B13; margin-top: 12px; opacity: .88; }}
.r-head {{ display: flex; justify-content: space-between; align-items: center; font: 500 13px "IBM Plex Mono"; }}
.pill {{ font: 500 11px "IBM Plex Mono"; padding: 3px 9px; border-radius: 999px; background: #EBF8F1; color: #18794E; }}
.pill.warn {{ background: #FEF5E6; color: #9A5B13; }}
.r-txt {{ margin: 8px 0 0; font-size: 15px; line-height: 1.42; color: #4F4866; }}
.r-txt b {{ color: #1C1530; }}
.verify {{ margin-top: 16px; background: #1F1538; color: #F3EEFB; border-radius: 10px; padding: 14px 16px; font: 500 12.5px/1.55 "IBM Plex Mono"; }}
.v-ok {{ color: #7EE0A6; }}
.v-hi {{ color: #FFDD7A; }}
</style></head><body><div class="card">
<div class="left">
  <div class="brand"><img src="{mark}" alt="">CLIO</div>
  <div class="eyebrow">AS9100 · Defense &amp; CUI · Nuclear / PRA</div>
  <h1>Answered from the <mark>released</mark> revision.</h1>
  <p class="sub">Revision-safe retrieval, deterministic code verification, SHA-256 Audit Evidence Packets &amp; Cosign-signed SBOMs inside your boundary.</p>
</div>
<div class="panel">
  <div class="p-eyebrow">Query: torque for 7731-204 bracket screws</div>
  <div class="rank">
    <div class="r-head"><span>#1 · WI-2140 rev G.pdf · §4.2</span><span class="pill">RELEASED REVISION</span></div>
    <p class="r-txt">Per ECN-0419 (effective Lot 2611), torque mounting screws to <b>32 ± 2 in-lb</b>.</p>
  </div>
  <div class="rank old">
    <div class="r-head"><span>#2 · WI-2140 rev F.pdf · §4.2</span><span class="pill warn">REPLACED BY REV G</span></div>
    <p class="r-txt">Torque mounting screws to 28 in-lb. <i>(Demoted; traceable for Lot 2608.)</i></p>
  </div>
  <div class="verify">
    <div><span class="v-ok">[PASS]</span> Deterministic code check (0 LLMs): figures, IDs &amp; polarity verified</div>
    <div><span class="v-ok">[PASS]</span> CLIO_PROFILE=secure · OFFLINE_MODE=1 · Cosign + OCI SPDX SBOM</div>
    <div><span class="v-hi">SHA-256</span> Audit Evidence Packet &amp; Day-2 QMS/SharePoint sync ready</div>
  </div>
</div>
</div></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--regulated-out", default=str(REGULATED_OUT))
    ap.add_argument("--all", action="store_true", help="also build regulated-preview.png")
    ap.add_argument("--channel", default="msedge", help="Playwright browser channel (msedge, chrome)")
    args = ap.parse_args()

    from PIL import Image
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        Image.open(SHOT).crop(CROP).save(tmp / "shot.png")
        fonts_uri = (LANDING / "fonts").as_uri()
        mark_uri = (LANDING / "clio-mark-dark.png").as_uri()
        (tmp / "card.html").write_text(PAGE.format(
            fonts=fonts_uri, mark=mark_uri,
            shot=(tmp / "shot.png").as_uri()), encoding="utf-8")
        if args.all:
            (tmp / "regulated.html").write_text(
                REGULATED_PAGE.format(fonts=fonts_uri, mark=mark_uri),
                encoding="utf-8",
            )
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel=args.channel, headless=True) if args.channel else p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 640})
            page.goto((tmp / "card.html").as_uri())
            page.wait_for_timeout(800)  # the fonts
            page.locator(".card").screenshot(path=args.out)
            print("wrote", args.out)
            if args.all:
                page.goto((tmp / "regulated.html").as_uri())
                page.wait_for_timeout(800)
                page.locator(".card").screenshot(path=args.regulated_out)
                print("wrote", args.regulated_out)
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
