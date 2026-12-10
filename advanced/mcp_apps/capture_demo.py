"""Record the demo: review 3 cases in the demo host and flag 1, saving screenshots.

Needs `pip install playwright` and a local Microsoft Edge or Chrome (no browser download):
    python advanced/mcp_apps/capture_demo.py --root . --browser msedge
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
SHOTS = HERE / "screenshots"
CASES = ["L3A_MOCK_021", "L3A_MOCK_007", "L3A_MOCK_082"]
FLAG_CASE, FLAG_REASON = "L3A_MOCK_082", "REFUND_AMOUNT_DOUBT"


def wait_until_up(url: str, seconds: float = 20) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except OSError:
            time.sleep(0.3)
    raise RuntimeError(f"{url} did not start")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--browser", default="msedge", help="msedge or chrome")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    host = subprocess.Popen([sys.executable, str(HERE / "demo_host.py"), "--root", args.root,
                             "--port", str(args.port)])
    try:
        wait_until_up(base + "/api/tools")
        SHOTS.mkdir(exist_ok=True)
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=args.browser)
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            for case_id in CASES:
                page.goto(f"{base}/?case={case_id}")
                view = page.frame_locator("iframe")
                view.locator("#title").filter(has_text=case_id).wait_for()
                view.locator("#timeline tr").first.wait_for()
                page.wait_for_timeout(400)  # let size-changed settle
                if case_id == FLAG_CASE:
                    view.locator("#reason").select_option(FLAG_REASON)
                    view.locator("#flag").click()
                    view.locator("#status").filter(has_text="đánh dấu").wait_for()
                    page.wait_for_timeout(300)
                page.screenshot(path=str(SHOTS / f"review_{case_id}.png"), full_page=True)
                print("saved", SHOTS / f"review_{case_id}.png")
            browser.close()
    finally:
        host.terminate()
        host.wait(timeout=10)


if __name__ == "__main__":
    main()
