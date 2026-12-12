"""Unit tests for the visual_agent package."""

from __future__ import annotations

import io
import json
import unittest

import cv2
import numpy as np
from PIL import Image, PngImagePlugin

from shared_contracts import BoundingBox, TextBlock, WindowContext
from visual_agent import (
    DOMAcceleratorAdapter,
    FrameDiffer,
    OSAccessibilityAdapter,
    ScreenCapturer,
    UniversalVisualAdapter,
    VisualOCREngine,
)


def _encode_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestFrameDiffer(unittest.TestCase):
    def setUp(self) -> None:
        self.differ = FrameDiffer(diff_threshold=18, min_area=100, padding=4, merge_distance=10)
        self.capturer = ScreenCapturer(default_width=800, default_height=600, force_headless=True)

    def test_first_frame_returns_full_region(self) -> None:
        frame = self.capturer.generate_synthetic_frame(show_popup=False)
        regions, frame_hash = self.differ.diff(None, frame)
        self.assertEqual(len(regions), 1)
        self.assertEqual(regions[0], BoundingBox(x=0, y=0, width=800, height=600))
        self.assertEqual(len(frame_hash), 16)

    def test_identical_frames_return_empty_regions(self) -> None:
        frame = self.capturer.generate_synthetic_frame(show_popup=False)
        regions, h1 = self.differ.diff(frame, frame)
        self.assertEqual(regions, [])
        self.assertEqual(h1, self.differ.compute_hash(frame))

    def test_popup_appearing_on_dashboard_detected(self) -> None:
        base = self.capturer.generate_synthetic_frame(show_popup=False)
        with_popup = self.capturer.generate_synthetic_frame(show_popup=True)

        regions, h_popup = self.differ.diff(base, with_popup)
        h_base = self.differ.compute_hash(base)

        self.assertNotEqual(h_base, h_popup)
        self.assertGreaterEqual(len(regions), 1)

        # Verify detected region covers the popup area and is much smaller than full frame
        total_area = sum(r.width * r.height for r in regions)
        self.assertLess(total_area, 800 * 600 * 0.5)
        # Popup in 800x600 is at (420..860, 240..480) clipped to 800x600
        self.assertTrue(
            any(r.x <= 430 and r.y <= 250 and r.width >= 300 and r.height >= 200 for r in regions)
        )

    def test_min_area_filters_small_noise_and_supports_rgba(self) -> None:
        arr1 = np.zeros((200, 200, 4), dtype=np.uint8)
        arr1[:, :, 3] = 255
        arr2 = arr1.copy()
        # 2x2 tiny noise (area 4 < min_area 100)
        arr2[10:12, 10:12, :3] = 255
        regions, _ = self.differ.diff(arr1, arr2)
        self.assertEqual(regions, [])

        # Large change (30x30 = 900 >= 100)
        arr2[80:110, 80:110, :3] = 255
        regions, _ = self.differ.diff(arr1, arr2)
        self.assertEqual(len(regions), 1)
        self.assertLessEqual(regions[0].x, 80)
        self.assertGreaterEqual(regions[0].x + regions[0].width, 110)


class TestVisualOCREngine(unittest.TestCase):
    def setUp(self) -> None:
        self.ocr = VisualOCREngine(min_box_width=15, min_box_height=10, padding=2)

    def test_extract_bboxes_and_colors_from_synthetic_text(self) -> None:
        # Create a light-gray canvas with dark text and a dark banner with white text
        canvas = np.full((240, 480, 3), 240, dtype=np.uint8)
        cv2.putText(
            canvas,
            "Hello World",
            (40, 70),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (15, 25, 40),
            2,
            cv2.LINE_AA,
        )

        # Dark blue banner at bottom with bright white text
        canvas[130:210, 20:460] = (20, 40, 90)
        cv2.putText(
            canvas,
            "Deploy Now",
            (50, 180),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.9,
            (250, 250, 250),
            2,
            cv2.LINE_AA,
        )

        blocks = self.ocr.extract_text_blocks(canvas)
        self.assertGreaterEqual(len(blocks), 2)

        top_blocks = [b for b in blocks if b.bbox.y < 110]
        bottom_blocks = [b for b in blocks if b.bbox.y >= 120]
        self.assertTrue(top_blocks, "Expected to detect top text block")
        self.assertTrue(bottom_blocks, "Expected to detect bottom text block")

        # Top block should have light background and dark text
        top_bg = top_blocks[0].bg_color
        top_fg = top_blocks[0].text_color
        self.assertGreater(int(top_bg[1:3], 16), 200)
        self.assertLess(int(top_fg[1:3], 16), 100)
        self.assertGreaterEqual(top_blocks[0].font_size, 12)

        # Bottom block should have dark blue background and bright text
        bot_bg = bottom_blocks[0].bg_color
        bot_fg = bottom_blocks[0].text_color
        self.assertLess(int(bot_bg[1:3], 16), 60)
        self.assertGreater(int(bot_fg[1:3], 16), 180)

    def test_hint_blocks_filtered_by_regions(self) -> None:
        canvas = np.full((300, 400, 3), 255, dtype=np.uint8)
        hints = [
            TextBlock(
                block_id="b1",
                text="Header",
                bbox=BoundingBox(x=10, y=10, width=100, height=24),
            ),
            TextBlock(
                block_id="b2",
                text="Popup Confirm",
                bbox=BoundingBox(x=150, y=150, width=120, height=28),
            ),
        ]
        popup_region = [BoundingBox(x=140, y=140, width=160, height=80)]
        result = self.ocr.extract_text_blocks(canvas, regions=popup_region, hint_blocks=hints)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].block_id, "b2")
        self.assertEqual(result[0].text, "Popup Confirm")

    def test_embedded_png_metadata_fallback(self) -> None:
        img = Image.new("RGB", (200, 100), color=(255, 255, 255))
        meta = PngImagePlugin.PngInfo()
        meta.add_text(
            "ocr_hints",
            json.dumps(
                [
                    {
                        "block_id": "meta_1",
                        "text": "Embedded Label",
                        "bbox": {"x": 10, "y": 10, "width": 80, "height": 20},
                    }
                ]
            ),
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG", pnginfo=meta)
        buf.seek(0)
        loaded = Image.open(buf)

        blocks = self.ocr.extract_text_blocks(loaded)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "Embedded Label")


class TestScreenCapturer(unittest.TestCase):
    def test_headless_capture_and_active_window(self) -> None:
        capturer = ScreenCapturer(default_width=640, default_height=360, force_headless=True)
        self.assertFalse(capturer.is_display_available())

        win = capturer.get_active_window()
        self.assertEqual(win.adapter_type, "visual")

        frame = capturer.capture_frame(win)
        self.assertEqual(frame.size, (640, 360))
        self.assertEqual(frame.mode, "RGB")

        raw_bytes = capturer.capture_bytes(win)
        self.assertTrue(raw_bytes.startswith(b"\x89PNG"))


class TestPlatformAdapters(unittest.TestCase):
    def setUp(self) -> None:
        self.capturer = ScreenCapturer(default_width=800, default_height=600, force_headless=True)
        self.visual_adapter = UniversalVisualAdapter(capturer=self.capturer)
        self.dom_adapter = DOMAcceleratorAdapter(visual_fallback=self.visual_adapter)
        self.a11y_adapter = OSAccessibilityAdapter(visual_fallback=self.visual_adapter)

    def test_adapter_names_and_window_support(self) -> None:
        self.assertEqual(self.visual_adapter.adapter_name, "universal_visual")
        self.assertEqual(self.dom_adapter.adapter_name, "web_dom")
        self.assertEqual(self.a11y_adapter.adapter_name, "os_accessibility")

        for adapter_type in ("visual", "dom", "accessibility", "mobile"):
            win = WindowContext(
                window_id="w1",
                app_name="App",
                process_name="app.exe",
                title="App",
                adapter_type=adapter_type,  # type: ignore[arg-type]
            )
            self.assertTrue(self.visual_adapter.supports_window(win))
            self.assertEqual(self.dom_adapter.supports_window(win), adapter_type == "dom")
            self.assertEqual(
                self.a11y_adapter.supports_window(win), adapter_type == "accessibility"
            )

    def test_universal_visual_adapter_frame_diff_workflow(self) -> None:
        win = WindowContext(
            window_id="dash_1",
            app_name="Dashboard",
            process_name="dash.exe",
            title="Analytics Dashboard",
            adapter_type="visual",
        )
        base_img = self.capturer.generate_synthetic_frame(win, show_popup=False)
        popup_img = self.capturer.generate_synthetic_frame(win, show_popup=True)

        # Frame 1: full extraction
        blocks_1 = self.visual_adapter.extract_blocks(win, frame_bytes=_encode_png(base_img))
        self.assertGreater(len(blocks_1), 0)
        h1 = self.visual_adapter.last_frame_hashes[win.window_id]

        # Frame 2: identical frame -> 0 delta blocks
        blocks_2 = self.visual_adapter.extract_blocks(win, frame_bytes=_encode_png(base_img))
        self.assertEqual(blocks_2, [])
        self.assertEqual(self.visual_adapter.last_frame_hashes[win.window_id], h1)

        # Frame 3: popup appears -> only popup-area blocks extracted
        blocks_3 = self.visual_adapter.extract_blocks(win, frame_bytes=_encode_png(popup_img))
        self.assertGreater(len(blocks_3), 0)
        self.assertNotEqual(self.visual_adapter.last_frame_hashes[win.window_id], h1)
        for blk in blocks_3:
            self.assertGreaterEqual(blk.bbox.x, 400)
            self.assertGreaterEqual(blk.bbox.y, 220)

    def test_dom_and_accessibility_json_payloads(self) -> None:
        payload = json.dumps(
            {
                "blocks": [
                    {
                        "block_id": "dom_1",
                        "text": "Submit Order",
                        "bbox": {"x": 20, "y": 40, "width": 120, "height": 32},
                        "font_size": 16,
                    }
                ]
            }
        ).encode("utf-8")

        dom_win = WindowContext(
            window_id="w_dom",
            app_name="Chrome",
            process_name="chrome.exe",
            title="Checkout",
            adapter_type="dom",
        )
        a11y_win = WindowContext(
            window_id="w_a11y",
            app_name="WPFApp",
            process_name="wpf.exe",
            title="Settings",
            adapter_type="accessibility",
        )

        dom_blocks = self.dom_adapter.extract_blocks(dom_win, frame_bytes=payload)
        a11y_blocks = self.a11y_adapter.extract_blocks(a11y_win, frame_bytes=payload)

        self.assertEqual(len(dom_blocks), 1)
        self.assertEqual(dom_blocks[0].text, "Submit Order")
        self.assertEqual(len(a11y_blocks), 1)
        self.assertEqual(a11y_blocks[0].block_id, "dom_1")


if __name__ == "__main__":
    unittest.main()
