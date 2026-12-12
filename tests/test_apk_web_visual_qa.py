"""Member 6: Cross-Platform Visual QA tests for APK (MobileAdapter) & Web Reader.

Covers:
1. MobileAdapter:
   - Layer A: AccessibilityNodeInfo JSON tree extraction (TextView, Button, EditText hints,
     nested children, filtering empty text/zero bounds).
   - Layer B: MediaProjection PNG image fallback when AccessibilityNodeInfo nodes are empty.
2. Live server static/web-reader routes (200 OK):
   - GET /demo-dashboard
   - GET /web-reader/universal-web-reader.js
   - GET /web-reader/manifest.json
3. Live server POST /api/v1/translate/elements:
   - source="dom" (appId="web-dashboard")
   - source="accessibility" (appId="erp-mobile-apk")
   - source="canvas" (appId="web-dashboard")
"""

from __future__ import annotations

import base64
import io
import json
import time
import unittest
import urllib.error
import urllib.request
from typing import Any

from PIL import Image, ImageDraw

from shared_contracts import BoundingBox, TextBlock, WindowContext
from visual_agent import MobileAdapter

LIVE_SERVER_URL = "http://127.0.0.1:8015"


def _make_mobile_window(window_id: str = "erp-mobile-win-1") -> WindowContext:
    return WindowContext(
        window_id=window_id,
        app_name="ERP Mobile APK",
        process_name="com.enterprise.erp",
        title="PurchaseOrdersActivity",
        dpi_scale=2.0,
        adapter_type="mobile",
    )


def _render_mediaprojection_png(width: int = 420, height: int = 300) -> bytes:
    """Create a synthetic MediaProjection PNG with high-contrast text-like regions."""
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([32, 40, 240, 74], fill=(20, 20, 20))
    draw.rectangle([32, 110, 300, 144], fill=(25, 25, 25))
    draw.rectangle([32, 180, 200, 214], fill=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _http_get(path: str, timeout: float = 10.0) -> tuple[int, bytes, float]:
    url = f"{LIVE_SERVER_URL}{path}"
    req = urllib.request.Request(url, method="GET")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = resp.status
        body = resp.read()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return status, body, elapsed_ms


def _http_post_json(
    path: str, payload: dict[str, Any], timeout: float = 15.0
) -> tuple[int, dict[str, Any], float]:
    url = f"{LIVE_SERVER_URL}{path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = resp.status
        body = json.loads(resp.read().decode("utf-8"))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return status, body, elapsed_ms


class TestMobileAdapterLayerA(unittest.TestCase):
    """Layer A: AccessibilityNodeInfo JSON tree extraction tests."""

    def test_adapter_identity_and_window_support(self) -> None:
        adapter = MobileAdapter()
        self.assertEqual(adapter.adapter_name, "mobile")
        self.assertTrue(adapter.supports_window(_make_mobile_window()))
        self.assertFalse(
            adapter.supports_window(
                WindowContext(
                    window_id="w_dom",
                    app_name="Browser",
                    process_name="chrome.exe",
                    title="Dashboard",
                    adapter_type="dom",
                )
            )
        )
        self.assertFalse(
            adapter.supports_window(
                WindowContext(
                    window_id="w_vis",
                    app_name="DesktopApp",
                    process_name="app.exe",
                    title="Main",
                    adapter_type="visual",
                )
            )
        )

    def test_accessibility_tree_widgets_nested_and_filtering(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("erp-tree-1")
        payload = {
            "nodes": [
                {
                    "id": "tv_header",
                    "className": "android.widget.TextView",
                    "text": "Purchase Orders",
                    "bounds": {"x": 24, "y": 48, "w": 280, "h": 40},
                    "fontSize": 20,
                    "textColor": "#0F172A",
                    "bgColor": "#FFFFFF",
                },
                {
                    "id": "empty_whitespace",
                    "className": "android.widget.TextView",
                    "text": "   \t\n ",
                    "bounds": {"x": 10, "y": 10, "w": 120, "h": 24},
                },
                {
                    "id": "null_text_container",
                    "className": "android.widget.LinearLayout",
                    "text": None,
                    "bounds": {"x": 0, "y": 96, "w": 400, "h": 260},
                    "children": [
                        {
                            "id": "et_search_hint",
                            "className": "android.widget.EditText",
                            "text": "Search invoices or vendor...",
                            "bounds": {"left": 24, "top": 110, "right": 376, "bottom": 158},
                            "fontSize": 14,
                        },
                        {
                            "id": "zero_width_hidden",
                            "className": "android.widget.TextView",
                            "text": "Invisible Width",
                            "bounds": {"x": 10, "y": 170, "w": 0, "h": 24},
                        },
                        {
                            "id": "zero_height_hidden",
                            "className": "android.widget.TextView",
                            "text": "Invisible Height",
                            "bounds": {"x": 10, "y": 170, "w": 100, "h": 0},
                        },
                        {
                            "id": "nested_frame",
                            "className": "android.widget.FrameLayout",
                            "text": "",
                            "bounds": {"x": 24, "y": 180, "w": 352, "h": 80},
                            "children": [
                                {
                                    "id": "btn_approve",
                                    "className": "android.widget.Button",
                                    "text": "Approve Order",
                                    "bounds": {"x": 36, "y": 196, "w": 180, "h": 48},
                                    "fontSize": 15,
                                    "textColor": "#FFFFFF",
                                    "bgColor": "#2563EB",
                                }
                            ],
                        },
                    ],
                },
            ]
        }

        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertEqual(len(blocks), 3)

        self.assertEqual(blocks[0].block_id, "tv_header")
        self.assertEqual(blocks[0].text, "Purchase Orders")
        self.assertEqual(blocks[0].bbox, BoundingBox(x=24, y=48, width=280, height=40))
        self.assertEqual(blocks[0].font_size, 20)

        self.assertEqual(blocks[1].block_id, "et_search_hint")
        self.assertEqual(blocks[1].text, "Search invoices or vendor...")
        self.assertEqual(blocks[1].bbox, BoundingBox(x=24, y=110, width=352, height=48))

        self.assertEqual(blocks[2].block_id, "btn_approve")
        self.assertEqual(blocks[2].text, "Approve Order")
        self.assertEqual(blocks[2].bbox, BoundingBox(x=36, y=196, width=180, height=48))
        self.assertEqual(blocks[2].bg_color, "#2563EB")

    def test_accessibility_list_payload_and_direction_handling(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("erp-tree-list")
        payload = [
            {
                "id": "rtl_label",
                "className": "android.widget.TextView",
                "text": "الحالة",
                "bounds": {"x": 200, "y": 40, "w": 120, "h": 30},
                "direction": "RTL",
            },
            {
                "id": "invalid_dir_label",
                "className": "android.widget.TextView",
                "text": "Status",
                "bounds": {"x": 20, "y": 40, "w": 100, "h": 30},
                "direction": "VERTICAL",
            },
        ]

        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0].direction, "RTL")
        self.assertEqual(blocks[1].direction, "LTR")


class TestMobileAdapterLayerB(unittest.TestCase):
    """Layer B: MediaProjection PNG image fallback tests."""

    def test_empty_nodes_with_base64_png_falls_back_to_mediaprojection_ocr(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("erp-layerb-b64")
        png_bytes = _render_mediaprojection_png()

        payload = {
            "nodes": [],
            "image_base64": base64.b64encode(png_bytes).decode("ascii"),
        }
        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertIsInstance(blocks, list)
        self.assertGreaterEqual(len(blocks), 1)
        self.assertTrue(all(isinstance(b, TextBlock) for b in blocks))

    def test_filtered_empty_nodes_with_screenshot_falls_back_to_ocr(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("erp-layerb-filtered")
        png_bytes = _render_mediaprojection_png()

        payload = {
            "nodes": [
                {
                    "id": "n_empty",
                    "className": "android.widget.TextView",
                    "text": "   ",
                    "bounds": {"x": 10, "y": 10, "w": 100, "h": 30},
                },
                {
                    "id": "n_zero",
                    "className": "android.widget.Button",
                    "text": "Hidden",
                    "bounds": {"x": 10, "y": 50, "w": 0, "h": 30},
                },
            ],
            "screenshot": base64.b64encode(png_bytes).decode("ascii"),
        }
        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertGreaterEqual(len(blocks), 1)

    def test_raw_png_bytes_fallback_and_frame_diff_deduplication(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("erp-layerb-raw-png")
        png_bytes = _render_mediaprojection_png()

        first_blocks = adapter.extract_blocks(window, frame_bytes=png_bytes)
        self.assertGreaterEqual(len(first_blocks), 1)

        # Identical second frame should be skipped by FrameDiffer
        second_blocks = adapter.extract_blocks(window, frame_bytes=png_bytes)
        self.assertEqual(second_blocks, [])

        # Resetting window state allows re-extraction
        adapter.reset_window_state(window.window_id)
        after_reset = adapter.extract_blocks(window, frame_bytes=png_bytes)
        self.assertGreaterEqual(len(after_reset), 1)


class TestLiveServerWebReaderAssets(unittest.TestCase):
    """Live server GET tests for demo dashboard and Web Reader assets."""

    def test_get_demo_dashboard_returns_200(self) -> None:
        try:
            status, body, elapsed_ms = _http_get("/demo-dashboard")
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("Enterprise Procurement", html)
        self.assertIn("universal-web-reader.js", html)
        self.assertGreater(elapsed_ms, 0.0)

    def test_get_universal_web_reader_js_returns_200(self) -> None:
        try:
            status, body, elapsed_ms = _http_get("/web-reader/universal-web-reader.js")
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        self.assertIn("__UNIVERSAL_WEB_READER_LOADED__", js)
        self.assertIn("/api/v1/translate/elements", js)
        self.assertGreater(elapsed_ms, 0.0)

    def test_get_web_reader_manifest_json_returns_200(self) -> None:
        try:
            status, body, elapsed_ms = _http_get("/web-reader/manifest.json")
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        manifest = json.loads(body.decode("utf-8"))
        self.assertEqual(manifest.get("manifest_version"), 3)
        self.assertIn("content_scripts", manifest)
        self.assertIn("universal-web-reader.js", manifest["content_scripts"][0]["js"])
        self.assertGreater(elapsed_ms, 0.0)


class TestLiveServerTranslateElements(unittest.TestCase):
    """Live server POST /api/v1/translate/elements for dom, accessibility, and canvas."""

    def test_translate_elements_source_dom_web_dashboard(self) -> None:
        payload = {
            "appId": "web-dashboard",
            "localeTarget": "hi-IN",
            "sourceLocale": "en",
            "elements": [
                {
                    "id": "dom_h1",
                    "text": "Enterprise Procurement & Operations Dashboard",
                    "bounds": {"x": 28, "y": 14, "w": 420, "h": 32},
                    "source": "dom",
                    "bgColor": "#0F172A",
                    "textColor": "#FFFFFF",
                    "fontSize": 18,
                },
                {
                    "id": "dom_btn_export",
                    "text": "Export Report",
                    "bounds": {"x": 640, "y": 80, "w": 140, "h": 36},
                    "source": "dom",
                    "bgColor": "#2563EB",
                    "textColor": "#FFFFFF",
                    "fontSize": 14,
                },
                {
                    "id": "dom_input_hint",
                    "text": "Search purchase orders...",
                    "bounds": {"x": 28, "y": 140, "w": 280, "h": 36},
                    "source": "dom",
                    "bgColor": "#FFFFFF",
                    "textColor": "#1A2233",
                    "fontSize": 14,
                },
            ],
        }
        try:
            status, body, _ = _http_post_json("/api/v1/translate/elements", payload)
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        self.assertEqual(body.get("appId"), "web-dashboard")
        self.assertEqual(body.get("localeTarget"), "hi-IN")
        self.assertEqual(body.get("normalizedLang"), "hi")
        elements = body.get("elements", [])
        self.assertEqual(len(elements), 3)
        for idx, el in enumerate(elements):
            self.assertEqual(el.get("id"), payload["elements"][idx]["id"])
            self.assertEqual(el.get("source"), "dom")
            self.assertTrue(el.get("translatedText"))
            self.assertEqual(el.get("bounds"), payload["elements"][idx]["bounds"])
            self.assertIn(el.get("sourceTier"), ("L1", "L2", "L3", "AI", "GLOSSARY"))

    def test_translate_elements_source_accessibility_erp_mobile_apk(self) -> None:
        payload = {
            "appId": "erp-mobile-apk",
            "localeTarget": "es-ES",
            "sourceLocale": "en",
            "elements": [
                {
                    "id": "apk_tv_title",
                    "text": "Pending Approvals",
                    "bounds": {"x": 24, "y": 48, "w": 260, "h": 40},
                    "source": "accessibility",
                    "bgColor": "#FFFFFF",
                    "textColor": "#0F172A",
                    "fontSize": 18,
                },
                {
                    "id": "apk_et_hint",
                    "text": "Enter vendor name",
                    "bounds": {"x": 24, "y": 110, "w": 320, "h": 44},
                    "source": "accessibility",
                    "bgColor": "#F8FAFC",
                    "textColor": "#475569",
                    "fontSize": 14,
                },
                {
                    "id": "apk_btn_submit",
                    "text": "Approve Order",
                    "bounds": {"x": 24, "y": 180, "w": 180, "h": 48},
                    "source": "accessibility",
                    "bgColor": "#15803D",
                    "textColor": "#FFFFFF",
                    "fontSize": 15,
                },
            ],
        }
        try:
            status, body, _ = _http_post_json("/api/v1/translate/elements", payload)
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        self.assertEqual(body.get("appId"), "erp-mobile-apk")
        self.assertEqual(body.get("localeTarget"), "es-ES")
        self.assertEqual(body.get("normalizedLang"), "es")
        elements = body.get("elements", [])
        self.assertEqual(len(elements), 3)
        for idx, el in enumerate(elements):
            self.assertEqual(el.get("id"), payload["elements"][idx]["id"])
            self.assertEqual(el.get("source"), "accessibility")
            self.assertTrue(el.get("translatedText"))
            self.assertEqual(el.get("bounds"), payload["elements"][idx]["bounds"])

    def test_translate_elements_source_canvas(self) -> None:
        payload = {
            "appId": "web-dashboard",
            "localeTarget": "fr-FR",
            "sourceLocale": "en",
            "elements": [
                {
                    "id": "canvas_kpi_1",
                    "text": "Monthly Spend",
                    "bounds": {"x": 40, "y": 260, "w": 160, "h": 28},
                    "source": "canvas",
                    "bgColor": "#FFFFFF",
                    "textColor": "#1E293B",
                    "fontSize": 13,
                },
                {
                    "id": "canvas_kpi_2",
                    "text": "Approved Budget",
                    "bounds": {"x": 240, "y": 260, "w": 170, "h": 28},
                    "source": "canvas",
                    "bgColor": "#FFFFFF",
                    "textColor": "#1E293B",
                    "fontSize": 13,
                },
            ],
        }
        try:
            status, body, _ = _http_post_json("/api/v1/translate/elements", payload)
        except urllib.error.URLError as exc:
            self.fail(f"Live server unreachable at {LIVE_SERVER_URL}: {exc}")

        self.assertEqual(status, 200)
        self.assertEqual(body.get("appId"), "web-dashboard")
        self.assertEqual(body.get("localeTarget"), "fr-FR")
        self.assertEqual(body.get("normalizedLang"), "fr")
        elements = body.get("elements", [])
        self.assertEqual(len(elements), 2)
        for idx, el in enumerate(elements):
            self.assertEqual(el.get("id"), payload["elements"][idx]["id"])
            self.assertEqual(el.get("source"), "canvas")
            self.assertTrue(el.get("translatedText"))
            self.assertEqual(el.get("bounds"), payload["elements"][idx]["bounds"])


if __name__ == "__main__":
    unittest.main()
