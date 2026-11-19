# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
TARGETS = {"social": ((1280, 640), "social-preview.png"), "hero": ((1600, 560), "banner.png")}

with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome")
    for mode, ((w, h), name) in TARGETS.items():
        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1 if mode == "social" else 2)
        page.goto((HERE / "banner.html").as_uri() + f"?mode={mode}")
        page.wait_for_load_state("networkidle")
        page.screenshot(path=str(HERE.parent / "images" / name))
        page.close()
    browser.close()
