#!/usr/bin/env python3
"""Generate the BalanceWhiz Open Graph share image (1200x630).

Uses the current on-accent logo (sparkline wordmark), not the retired
stacked-stones mark.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "frontend" / "assets" / "balance-whiz-logo-on-accent.svg"
OUT = ROOT / "frontend" / "assets" / "og-image-v2.png"
W, H = 1200, 630

HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {{ margin: 0; width: 1200px; height: 630px; background: #0B3D2E; }}
  body {{
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    color: #fff;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    box-sizing: border-box;
    padding: 36px 64px 32px;
  }}
  .logo {{ width: 520px; height: 78px; display: block; margin-bottom: 22px; }}
  .eyebrow {{
    margin: 0 0 22px;
    color: #D6ECE0;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: 0.16em;
  }}
  h1 {{
    margin: 0;
    text-align: center;
    font-size: 68px;
    line-height: 1.08;
    font-weight: 700;
    letter-spacing: -0.02em;
  }}
  .tag {{
    margin: 22px 0 0;
    color: #B8EBC9;
    font-size: 30px;
    font-weight: 500;
    letter-spacing: -0.01em;
  }}
  .url {{
    margin: 18px 0 0;
    color: #B8EBC9;
    font-size: 26px;
    font-weight: 500;
  }}
</style>
</head>
<body>
  {logo}
  <p class="eyebrow">PERSONAL CASH FLOW FORECASTING</p>
  <h1>The right money.<br>In the right place.<br>At the right time.</h1>
  <p class="tag">Make the most of your money. And your time.</p>
  <p class="url">balancewhiz.com</p>
</body>
</html>
"""


def chrome_executable() -> str:
    candidates = [
        ROOT / "e2e/.playwright-browsers/chromium-1223/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise SystemExit("Chrome is required to render the current BalanceWhiz logo.")


def logo_markup() -> str:
    svg = LOGO.read_text(encoding="utf-8")
    svg = svg.replace("<svg ", '<svg class="logo" ', 1)
    return svg


def main() -> None:
    from playwright.sync_api import sync_playwright

    html = HTML.format(logo=logo_markup())
    page_path = OUT.with_suffix(".preview.html")
    page_path.write_text(html, encoding="utf-8")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=chrome_executable())
            page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
            page.goto(page_path.as_uri())
            page.wait_for_timeout(200)
            shot = page.screenshot(type="png")
            browser.close()
    finally:
        page_path.unlink(missing_ok=True)

    image = Image.open(io.BytesIO(shot)).convert("RGB")
    image = image.resize((W, H), Image.Resampling.LANCZOS)
    image = image.quantize(colors=128, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(OUT, format="PNG", optimize=True)
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
