"""End-to-end Playwright check of web_reader against live Vercel API."""

from __future__ import annotations

import http.server
import tempfile
import threading
from pathlib import Path
from playwright.sync_api import sync_playwright

HTML = """<!DOCTYPE html>
<html>
<body>
  <nav>
    <a href="#">Overview</a>
    <a href="#">My Punches &amp; Clock</a>
    <a href="#">My Requests</a>
    <a href="#">Apply for Leave</a>
  </nav>
  <main>
    <h1>Quick Navigation</h1>
    <button>View Document</button>
    <button>Order</button>
    <table><thead><tr><th>Order</th><th>Account Status</th></tr></thead></table>
  </main>
  <script
    src="https://universal-screen-translation.vercel.app/web-reader/universal-web-reader.js"
    data-api-base="https://universal-screen-translation.vercel.app"
    data-locale="zh-CN"
    data-app-id="e2e-check"
  ></script>
</body>
</html>
"""


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "index.html").write_text(HTML, encoding="utf-8")

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=tmp, **kwargs)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page()
                page.on("pageerror", lambda err: print("PAGEERROR:", err))
                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
                page.wait_for_function(
                    '() => document.querySelector("h1").textContent.includes("快速导航")',
                    timeout=15000,
                )
                texts = page.evaluate(
                    """() => ({
                        nav: Array.from(document.querySelectorAll('nav a')).map(a => a.textContent),
                        h1: document.querySelector('h1').textContent,
                        btns: Array.from(document.querySelectorAll('button')).map(b => b.textContent),
                        ths: Array.from(document.querySelectorAll('th')).map(t => t.textContent),
                    })"""
                )
                print("TRANSLATED:", texts)
                assert "[zh-cn]" not in str(texts).lower()

                page.evaluate("() => window.UniversalWebReader.setEnabled(false)")
                print("STATS_AFTER:", page.evaluate("() => window.UniversalWebReader.getStats()"))
                page.wait_for_timeout(150)
                restored = page.evaluate('() => document.querySelector("h1").textContent')
                print("RESTORED:", restored)
                assert restored == "Quick Navigation"
                browser.close()
        finally:
            srv.shutdown()

    print("E2E_VERCEL_READER_PASSED")


if __name__ == "__main__":
    main()
