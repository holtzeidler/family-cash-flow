#!/usr/bin/env python3
"""Generate the BalanceWhiz email header wordmark (PNG, on the dark green header).

Email clients do not show SVG, so this rasterizes the site's on-accent logo at 3x
for sharp display at EMAIL_LOGO_WIDTH x EMAIL_LOGO_HEIGHT in email_templates.py.
The background is the header green, so the image matches the header cell when a
client ignores transparency or applies dark mode.
"""
from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "frontend" / "assets" / "balance-whiz-logo-on-accent.svg"
OUT = ROOT / "frontend" / "assets" / "email-logo.png"
HEADER_BG = "#0B3D2E"
W, H = 200, 30
SCALE = 3

HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {{ margin: 0; width: {w}px; height: {h}px; background: {bg}; overflow: hidden; }}
  .logo {{ width: {w}px; height: {h}px; display: block; }}
</style>
</head>
<body>{logo}</body>
</html>
"""


def chrome_executable() -> str:
    override = os.environ.get("BW_CHROME", "").strip()
    candidates = [
        Path(override) if override else None,
        ROOT / "e2e/.playwright-browsers/chromium-1223/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ]
    candidates = [path for path in candidates if path is not None]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise SystemExit("Chrome is required to render the current BalanceWhiz logo.")


def main() -> None:
    from playwright.sync_api import sync_playwright

    svg = LOGO.read_text(encoding="utf-8").replace("<svg ", '<svg class="logo" ', 1)
    html = HTML.format(w=W, h=H, bg=HEADER_BG, logo=svg)
    page_path = OUT.with_suffix(".preview.html")
    page_path.write_text(html, encoding="utf-8")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=chrome_executable())
            page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=SCALE)
            page.goto(page_path.as_uri())
            page.wait_for_timeout(200)
            shot = page.screenshot(type="png")
            browser.close()
    finally:
        page_path.unlink(missing_ok=True)

    image = Image.open(io.BytesIO(shot)).convert("RGB")
    # The SVG viewBox leaves empty space after "Whiz"; trim it so the header can size the image exactly.
    background = Image.new("RGB", image.size, HEADER_BG)
    bbox = ImageChops.difference(image, background).getbbox()
    if bbox:
        right = min(image.width, bbox[2] + 2 * SCALE)
        right += (-right) % SCALE
        image = image.crop((0, 0, min(image.width, right), image.height))
    image = image.quantize(colors=64, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    image.save(OUT, format="PNG", optimize=True)
    print(
        f"Wrote {OUT} ({OUT.stat().st_size} bytes, {image.width}x{image.height}; "
        f"display {image.width // SCALE}x{image.height // SCALE})"
    )


if __name__ == "__main__":
    main()
