"""Unit tests for MobileAdapter (Android AccessibilityService + MediaProjection fallback)."""

from __future__ import annotations

import base64
import io
import json
import unittest

from PIL import Image, ImageDraw

from shared_contracts import BoundingBox, TextBlock, WindowContext
from visual_agent import MobileAdapter


def _make_mobile_window(window_id: str = "android_win_1") -> WindowContext:
    return WindowContext(
        window_id=window_id,
        app_name="SampleAndroidApp",
        process_name="com.example.app",
        title="MainActivity",
        dpi_scale=2.0,
        adapter_type="mobile",
    )


def _render_synthetic_screen_bytes(fmt: str = "PNG") -> bytes:
    """Create a synthetic mobile screen image with high-contrast text-like blocks."""
    img = Image.new("RGB", (400, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Draw crisp dark text-like bars that VisualOCREngine detects reliably
    draw.rectangle([40, 50, 220, 82], fill=(20, 20, 20))
    draw.rectangle([40, 120, 260, 152], fill=(30, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class TestMobileAdapter(unittest.TestCase):
    """Tests for Layer A (AccessibilityNodeInfo) and Layer B (MediaProjection OCR)."""

    def test_export_and_window_support(self) -> None:
        adapter = MobileAdapter()
        self.assertEqual(adapter.adapter_name, "mobile")

        mobile_win = _make_mobile_window()
        visual_win = WindowContext(
            window_id="w_vis",
            app_name="App",
            process_name="app.exe",
            title="App",
            adapter_type="visual",
        )
        dom_win = WindowContext(
            window_id="w_dom",
            app_name="Chrome",
            process_name="chrome.exe",
            title="Tab",
            adapter_type="dom",
        )

        self.assertTrue(adapter.supports_window(mobile_win))
        self.assertFalse(adapter.supports_window(visual_win))
        self.assertFalse(adapter.supports_window(dom_win))

    def test_layer_a_accessibility_node_info_dict_payload(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window()
        payload = {
            "nodes": [
                {
                    "id": "node_title",
                    "text": "Welcome Back",
                    "bounds": {"x": 24, "y": 48, "w": 300, "h": 42},
                    "className": "android.widget.TextView",
                },
                {
                    "id": "node_empty",
                    "text": "   ",
                    "bounds": {"x": 10, "y": 10, "w": 100, "h": 20},
                    "className": "android.view.View",
                },
                {
                    "id": "node_zero_bounds",
                    "text": "Hidden",
                    "bounds": {"x": 0, "y": 0, "w": 0, "h": 20},
                    "className": "android.widget.TextView",
                },
                {
                    "id": "node_container",
                    "text": None,
                    "bounds": {"x": 0, "y": 100, "w": 400, "h": 200},
                    "className": "android.widget.LinearLayout",
                    "children": [
                        {
                            "id": "node_btn",
                            "text": "Continue",
                            "bounds": {"x": 60, "y": 140, "w": 180, "h": 48},
                            "className": "android.widget.Button",
                        }
                    ],
                },
            ]
        }

        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0].block_id, "node_title")
        self.assertEqual(blocks[0].text, "Welcome Back")
        self.assertEqual(blocks[0].bbox, BoundingBox(x=24, y=48, width=300, height=42))

        self.assertEqual(blocks[1].block_id, "node_btn")
        self.assertEqual(blocks[1].text, "Continue")
        self.assertEqual(blocks[1].bbox, BoundingBox(x=60, y=140, width=180, height=48))

    def test_layer_a_accessibility_node_list_payload(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window()
        payload = [
            {
                "id": "item_1",
                "text": "Settings",
                "bounds": {"x": 16, "y": 80, "w": 150, "h": 32},
                "className": "android.widget.TextView",
            }
        ]

        blocks = adapter.extract_blocks(
            window, frame_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].block_id, "item_1")
        self.assertEqual(blocks[0].text, "Settings")
        self.assertEqual(blocks[0].bbox, BoundingBox(x=16, y=80, width=150, height=32))

    def test_layer_b_mediaprojection_image_fallback_and_frame_diff(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("android_img_1")

        png_bytes = _render_synthetic_screen_bytes("PNG")
        blocks_first = adapter.extract_blocks(window, frame_bytes=png_bytes)
        self.assertGreaterEqual(len(blocks_first), 1)
        self.assertTrue(all(isinstance(b, TextBlock) for b in blocks_first))

        # Identical second frame should be deduplicated by FrameDiffer
        blocks_second = adapter.extract_blocks(window, frame_bytes=png_bytes)
        self.assertEqual(blocks_second, [])

        # Resetting window state or sending JPEG frame works as well
        adapter.reset_window_state("android_img_1")
        jpg_bytes = _render_synthetic_screen_bytes("JPEG")
        blocks_jpg = adapter.extract_blocks(window, frame_bytes=jpg_bytes)
        self.assertGreaterEqual(len(blocks_jpg), 1)

    def test_layer_b_empty_nodes_fallback(self) -> None:
        adapter = MobileAdapter()
        window = _make_mobile_window("android_empty_nodes")

        # Empty nodes without screenshot -> falls back to headless ScreenCapturer + OCR
        empty_payload = json.dumps({"nodes": []}).encode("utf-8")
        blocks = adapter.extract_blocks(window, frame_bytes=empty_payload)
        self.assertIsInstance(blocks, list)
        self.assertGreaterEqual(len(blocks), 1)

        # Empty nodes with base64 screenshot -> decodes image and runs FrameDiffer + OCR
        adapter.reset_window_state("android_empty_nodes")
        png_bytes = _render_synthetic_screen_bytes("PNG")
        payload_with_img = json.dumps(
            {
                "nodes": [{"id": "n1", "text": "  ", "bounds": {"x": 0, "y": 0, "w": 10, "h": 10}}],
                "image_base64": base64.b64encode(png_bytes).decode("ascii"),
            }
        ).encode("utf-8")
        blocks_from_img = adapter.extract_blocks(window, frame_bytes=payload_with_img)
        self.assertGreaterEqual(len(blocks_from_img), 1)


if __name__ == "__main__":
    unittest.main()
