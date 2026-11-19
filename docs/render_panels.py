"""Render the real editor UI with sample host responses using Playwright and installed Chrome."""
import json
import shutil
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {"D:/Wedding/Camera A/A001_014.mov": "Camera A",
          "D:/Wedding/Camera B/B001_009.mov": "Camera B",
          "D:/Wedding/Recorder/Ceremony.wav": "Recorder"}


def main():
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
        folder = Path(temp)
        shutil.copytree(ROOT / "plugins/shared", folder, dirs_exist_ok=True)
        browser = playwright.chromium.launch(channel="chrome")
        for name, slug in (("DaVinci Resolve Studio", "resolve"), ("Premiere Pro", "premiere")):
            bridge = """
            (() => {
            const groups = GROUPS;
            window.synco = {
                name: NAME,
                restore: NAME === "Premiere Pro" ? null : async () => {},
                selection: async () => ({project: "Wedding", name: "Ceremony", original: "1", paths: Object.keys(groups)}),
                start: async kind => kind,
                job: async id => id === "groups"
                    ? {state: "complete", done: 100, result: {groups, warnings: []}}
                    : {state: "running", done: 58, eta: 4, message: "Matching Camera A and recorder"},
                release() {}
            };
            })();"""
            (folder / "host.js").write_text(bridge.replace("GROUPS", json.dumps(GROUPS))
                                           .replace("NAME", json.dumps(name)), encoding="utf-8")
            page = browser.new_page(viewport={"width": 430, "height": 620}, device_scale_factor=1.5)
            page.goto((folder / "index.html").as_uri())
            page.get_by_role("button", name="Read source").click()
            page.get_by_text("3 clips loaded").wait_for()
            page.get_by_text("Ceremony - Synced").wait_for()
            if slug == "premiere":
                page.get_by_role("button", name="Sync", exact=True).click()
                page.get_by_text("Matching Camera A and recorder", exact=False).wait_for()
                assert page.get_by_role("button", name="Cancel").is_enabled()
            page.screenshot(path=ROOT / "docs/images" / (slug + "-panel.png"), full_page=True)
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
