"""Makes the website's images (docs/images/) from the screenshots and the icon: lighter WebP
screenshots, the small icons, and the preview shown when someone shares the link. Run it after
packaging/make_screenshots.py (same requirements, plus Pillow):

    .venv-build/bin/python packaging/make_website_images.py
"""
import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

DOCS = Path(__file__).resolve().parent.parent / "docs"
SHOTS = DOCS / "screenshots"
OUT = DOCS / "images"

# The screenshots on the website. Whole windows fade out at the bottom (.frame.fade), so only their
# top is needed: the tallest the page shows is 2000 x 1700, on phones.
WINDOWS = ["overview-simple-light", "overview-simple-dark", "outlook-light", "outlook"]
OTHERS = ["starter", "starter-dark", "transaction-simple", "transaction-simple-dark", "offer", "offer-dark",
          "open-anyway", "run-anyway"]

PREVIEW = """<!doctype html><meta charset="utf-8"><style>
  @font-face { font-family: Geist; src: url("fonts/Geist.woff2"); font-weight: 100 900; }
  * { box-sizing: border-box; margin: 0; }
  body { position: relative; width: 1200px; height: 630px; overflow: hidden; font-family: Geist; color: #1e2a31;
         background: radial-gradient(70% 85% at 0% 100%, rgba(135, 187, 162, .6), transparent 72%),
                     radial-gradient(65% 80% at 100% 0%, rgba(85, 130, 139, .38), transparent 72%), #f0f6f0; }
  .text { position: absolute; left: 72px; top: 72px; bottom: 72px; width: 500px; display: flex; flex-direction: column; }
  .brand { display: flex; align-items: center; gap: 16px; font-size: 38px; letter-spacing: -.02em; }
  .brand img { width: 60px; height: 60px; }
  h1 { margin-top: auto; font-size: 68px; line-height: 1.06; letter-spacing: -.035em; font-weight: 500; }
  p { margin: 26px 0 auto; font-size: 28px; line-height: 1.35; color: #3b6064; }
  .chip { align-self: flex-start; padding: 10px 22px; border: 1px solid #cfe0d2; border-radius: 99px;
          background: rgba(250, 253, 250, .74); font-size: 22px; color: #364958; }
  .window { position: absolute; left: 630px; top: 72px; width: 680px; height: 720px; border-radius: 26px; overflow: hidden;
            border: 1px solid #cfe0d2; box-shadow: 0 30px 70px rgba(54, 73, 88, .25); background: #f0f6f0; }
  .window img { position: absolute; width: 940px; left: -72px; top: -74px; }
</style>
<div class="text">
  <div class="brand"><img src="icon.png">Budget</div>
  <h1>A calm budget, from your very first euro.</h1>
  <p>No account, no subscription, no cloud.</p>
  <div class="chip">Free for Mac and Windows</div>
</div>
<div class="window"><img src="screenshots/overview-simple-light.png"></div>"""


def screenshots():
    for name in WINDOWS + OTHERS:
        image = Image.open(SHOTS / f"{name}.png")
        if name in WINDOWS:
            image = image.crop((0, 0, 2000, 1700))
        image.save(OUT / f"{name}.webp", quality=90, method=6)


def icons():
    icon = Image.open(DOCS / "icon.png").convert("RGBA")
    tile = icon.crop((100, 100, 924, 924))  # without the Mac icon's empty margin
    for name, px in (("favicon-32", 32), ("favicon-192", 192), ("logo", 96)):
        (icon if name == "logo" else tile).resize((px, px), Image.LANCZOS).save(OUT / f"{name}.png", optimize=True)
    # iPhones round the corners themselves and show transparency as black: fill them with the icon's own gradient.
    filled = Image.new("RGBA", (1, 256))
    for y in range(256):
        t = y / 255
        filled.putpixel((0, y), (round(85 - 31 * t), round(130 - 57 * t), round(139 - 51 * t), 255))  # as in make_icon.py
    filled = filled.resize(icon.size)
    filled.alpha_composite(icon)
    filled.crop((100, 100, 924, 924)).convert("RGB").resize((180, 180), Image.LANCZOS).save(OUT / "apple-touch-icon.png", optimize=True)


def preview():
    page_file = DOCS / "preview.tmp.html"  # in docs/, so its font and images load
    page_file.write_text(PREVIEW, encoding="utf-8")
    try:
        with sync_playwright() as p:
            browser = p.webkit.launch()
            page = browser.new_page(viewport={"width": 1200, "height": 630})
            page.goto(page_file.as_uri())
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(500)
            png = page.screenshot()
            browser.close()
    finally:
        page_file.unlink()
    # A JPEG: some apps skip previews that are large files.
    Image.open(io.BytesIO(png)).convert("RGB").save(OUT / "social-preview.jpg", quality=90, optimize=True)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    screenshots()
    icons()
    preview()
    print(f"Saved the website's images to {OUT}")
