"""Record the AG-UI demo against `day24 mock-server --fault-rate 0.05`.

Investigates cases until the UI shows a tool call that was retried and still completed,
asks two follow-up questions in the chat, and saves a screenshot.

    python advanced/ag_ui/capture_demo.py --root . --browser msedge
Needs `pip install playwright` and a local Edge/Chrome; .env must hold MCP_API_KEY.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
SHOTS = HERE / "screenshots"
CANDIDATES = ["L3A_MOCK_021", "L3A_MOCK_022", "L3A_MOCK_046", "L3A_MOCK_063", "L3A_MOCK_092",
              "L3A_MOCK_094", "L3A_MOCK_002", "L3A_MOCK_015", "L3A_MOCK_020", "L3A_MOCK_025",
              "L3A_MOCK_013", "L3A_MOCK_030", "L3A_MOCK_005", "L3A_MOCK_010", "L3A_MOCK_032",
              "L3A_MOCK_038", "L3A_MOCK_039", "L3A_MOCK_048", "L3A_MOCK_053", "L3A_MOCK_057",
              "L3A_MOCK_060", "L3A_MOCK_063", "L3A_MOCK_071", "L3A_MOCK_092", "L3A_MOCK_094"]
QUESTIONS = ["hoàn bao nhiêu?", "ai chịu trách nhiệm?", "bằng chứng nào?"]


def wait_up(url: str, seconds: float = 30) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except OSError as exc:
            if "HTTP Error" in str(exc):  # the server answered, just not 200 (e.g. 405 on /mcp)
                return
            time.sleep(0.3)
    raise RuntimeError(f"{url} did not start")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--fault-rate", default="0.05")
    parser.add_argument("--browser", default="msedge")
    args = parser.parse_args()
    day24 = shutil.which("day24") or str(Path(sys.executable).with_name("day24"))
    mock = subprocess.Popen([day24, "mock-server", "--fault-rate", args.fault_rate], cwd=args.root)
    app = subprocess.Popen([sys.executable, str(HERE / "server.py"), "--root", args.root,
                            "--port", str(args.port)])
    base = f"http://127.0.0.1:{args.port}"
    try:
        wait_up("http://127.0.0.1:8001/mcp")
        wait_up(base + "/cases")
        SHOTS.mkdir(exist_ok=True)
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=args.browser)
            page = browser.new_page(viewport={"width": 1500, "height": 980})
            for attempt, case_id in enumerate(CANDIDATES, 1):
                page.goto(f"{base}/?case={case_id}")
                page.locator("#case option").first.wait_for(state="attached")
                page.select_option("#case", case_id)
                page.click("#investigate")
                page.locator("#run-status").filter(has_text="done").wait_for(timeout=60000)
                retried = page.locator("#tools .pill.warn").count()
                print(f"try {attempt}: {case_id} -> retried tool calls: {retried}")
                if retried:
                    break
            for question in QUESTIONS:
                before = page.locator(".msg.assistant").count()
                page.fill("#q", question)
                page.click(".ask button")
                page.locator(".msg.assistant").nth(before).wait_for()
                page.wait_for_timeout(300)
            page.screenshot(path=str(SHOTS / "agui_timeline_chat.png"), full_page=True)
            print("saved", SHOTS / "agui_timeline_chat.png", "case", case_id)
            browser.close()
    finally:
        for proc in (app, mock):
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
