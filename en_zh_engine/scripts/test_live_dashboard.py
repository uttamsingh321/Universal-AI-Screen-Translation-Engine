"""Automated Playwright test script for live Web Dashboard translation.

Starts local translation API (src/api/server.py on port 8000), opens
https://xhr.ismartux.com/attendance/holidays in a visible browser (pausing for
manual login if needed), injects web/universal-translator.js, saves before/after
screenshots in test_results/, and prints a translation report.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
import httpx
from playwright.sync_api import sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_READER_PATH = PROJECT_ROOT / "web" / "universal-translator.js"
RESULTS_DIR = PROJECT_ROOT / "test_results"
TARGET_URL = "https://xhr.ismartux.com/attendance/holidays"
API_HEALTH_URL = "http://127.0.0.1:8000/health"


def ensure_api_server() -> subprocess.Popen | None:
    try:
        r = httpx.get(API_HEALTH_URL, timeout=1.5)
        if r.status_code == 200:
            print("[API] Reusing existing server on http://127.0.0.1:8000")
            return None
    except Exception:
        pass

    print("[API] Starting local translation API (src/api/server.py) on port 8000...")
    env = os.environ.copy()
    env["PORT"] = "8000"
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.api.server"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 30.0
    while time.time() < deadline:
        try:
            r = httpx.get(API_HEALTH_URL, timeout=1.5)
            if r.status_code == 200:
                print("[API] Ready:", r.json().get("service"))
                return proc
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("Local translation API failed to start within 30s")


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    server_proc = ensure_api_server()
    js_code = WEB_READER_PATH.read_text(encoding="utf-8")

    try:
        with sync_playwright() as p:
            # Prefer installed Chrome/Edge so no separate Chromium download is needed
            browser = None
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs = {"headless": False}
                    if channel:
                        kwargs["channel"] = channel
                    browser = p.chromium.launch(**kwargs)
                    print(f"[BROWSER] Launched chromium (channel={channel or 'bundled'})")
                    break
                except Exception:
                    continue
            if browser is None:
                raise RuntimeError("Could not launch Chrome, Edge, or bundled Chromium.")

            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                bypass_csp=True,
            )

            # Bridge http://localhost:8000/translate through Playwright -> local Flask API
            # to avoid Chrome HTTPS->HTTP Private Network Access blocks.
            def _handle_translate_route(route) -> None:
                if route.request.method == "OPTIONS":
                    route.fulfill(
                        status=204,
                        headers={
                            "Access-Control-Allow-Origin": "*",
                            "Access-Control-Allow-Methods": "POST, OPTIONS",
                            "Access-Control-Allow-Headers": "Content-Type",
                            "Access-Control-Allow-Private-Network": "true",
                        },
                    )
                    return
                body = route.request.post_data or "{}"
                api_resp = httpx.post(
                    "http://127.0.0.1:8000/translate",
                    content=body,
                    headers={"Content-Type": "application/json"},
                    timeout=30.0,
                )
                route.fulfill(
                    status=api_resp.status_code,
                    content_type="application/json",
                    headers={"Access-Control-Allow-Origin": "*"},
                    body=api_resp.text,
                )

            context.route("http://localhost:8000/translate", _handle_translate_route)
            page = context.new_page()
            print(f"[NAV] Opening {TARGET_URL} ...")
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)

            # Check if redirected to a login page
            if "/attendance/holidays" not in page.url or page.locator("input[type='password']").count() > 0:
                print(
                    "\n[AUTH] Login screen detected at:",
                    page.url,
                    "\n       Please complete login in the browser window. Waiting up to 120s for /attendance/holidays...",
                )
                deadline = time.time() + 120.0
                while time.time() < deadline:
                    if "/attendance/holidays" in page.url and page.locator("input[type='password']").count() == 0:
                        break
                    page.wait_for_timeout(1000)
                if "/attendance/holidays" not in page.url:
                    print("[NAV] Navigating to /attendance/holidays after login...", flush=True)
                    page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2000)

            page.wait_for_timeout(1500)
            # Inject web/universal-translator.js (mounts #ut-enable-translator-btn)
            page.evaluate(js_code)
            page.wait_for_selector("#ut-enable-translator-btn", timeout=5000)

            before_path = RESULTS_DIR / "before_holidays.png"
            page.screenshot(path=str(before_path), full_page=True)
            print(f"[SCREENSHOT] Saved before screenshot -> {before_path}", flush=True)

            # Click "Enable Translator" button (ON)
            t_click = time.perf_counter()
            page.click("#ut-enable-translator-btn")
            page.wait_for_function(
                "() => window.UniversalTranslator && window.UniversalTranslator.isEnabled() && window.UniversalTranslator.getReport().lastFullPageMs > 0",
                timeout=30000,
            )
            wall_ms = round((time.perf_counter() - t_click) * 1000.0, 3)
            page.wait_for_timeout(500)

            after_path = RESULTS_DIR / "after_holidays.png"
            page.screenshot(path=str(after_path), full_page=True)
            print(f"[SCREENSHOT] Saved after screenshot  -> {after_path}", flush=True)

            res = page.evaluate("() => window.UniversalTranslator.getReport()")
            res["playwrightClickToTranslatedMs"] = wall_ms

            # Click again (OFF) to verify instant English restore
            page.click("#ut-enable-translator-btn")
            page.wait_for_timeout(200)
            restore_report = page.evaluate("() => window.UniversalTranslator.getReport()")
            res["restoredMs"] = restore_report.get("lastRestoreMs", 0)
            res["restoredToEnglish"] = not restore_report.get("enabled", True)

            print("\n=== LIVE DASHBOARD TRANSLATION REPORT ===")
            print(json.dumps(res, indent=2, ensure_ascii=False))
            report_path = RESULTS_DIR / "live_dashboard_report.json"
            report_path.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")

            browser.close()
    finally:
        if server_proc is not None:
            server_proc.terminate()
            server_proc.wait(timeout=5)


if __name__ == "__main__":
    main()
