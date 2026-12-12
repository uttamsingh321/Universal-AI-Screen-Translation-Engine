"""Member 6: Cross-Platform Visual QA automated test suite.

Covers:
1. Synthetic UI frames across diverse app types (Web React/Electron, Desktop .NET WPF/Java Swing,
   Legacy SAP GUI/Oracle Forms, and VDI/PDF).
2. Frame-diffing on scrolling, popup/dropdown overlays, and unchanged frames (0 delta blocks).
3. Multi-monitor DPI scaling (1.0, 1.5, 2.0), transparent RGBA overlay rendering,
   and ClickThroughOverlay(headless=True) lifecycle.
4. End-to-end POST /api/v1/translate/frame against live server at http://127.0.0.1:8015.
"""

from __future__ import annotations

import base64
import io
import json
import time
import unittest
import urllib.error
import urllib.request
import uuid

from PIL import Image, ImageDraw, PngImagePlugin

from overlay_engine.click_through import ClickThroughOverlay
from overlay_engine.renderer import OverlayRenderer, build_overlay_commands
from overlay_engine.typography import TypographyMatcher, load_font
from shared_contracts import BoundingBox, TextBlock, TranslatedBlock, WindowContext
from visual_agent.frame_diff import FrameDiffer
from visual_agent.visual_adapter import (
    DOMAcceleratorAdapter,
    OSAccessibilityAdapter,
    UniversalVisualAdapter,
)

LIVE_SERVER_URL = "http://127.0.0.1:8015"


def _encode_png(image: Image.Image, ocr_hints: list[TextBlock] | None = None) -> bytes:
    buf = io.BytesIO()
    if ocr_hints is not None:
        meta = PngImagePlugin.PngInfo()
        meta.add_text(
            "ocr_hints",
            json.dumps([b.model_dump() for b in ocr_hints]),
        )
        image.save(buf, format="PNG", pnginfo=meta)
    else:
        image.save(buf, format="PNG")
    return buf.getvalue()


def _make_web_react_frame(width: int = 800, height: int = 500) -> Image.Image:
    """Simulate a modern React/Electron dark-header web dashboard."""
    img = Image.new("RGB", (width, height), "#F4F6F9")
    draw = ImageDraw.Draw(img)
    font_lg = load_font(20)
    font_md = load_font(15)

    # Top navbar
    draw.rectangle([0, 0, width, 56], fill="#1E293B")
    draw.text((24, 16), "Analytics Dashboard", fill="#F8FAFC", font=font_lg)
    draw.rectangle([620, 12, 770, 44], fill="#3B82F6")
    draw.text((642, 19), "Export Report", fill="#FFFFFF", font=font_md)

    # Card 1
    draw.rectangle([24, 80, 380, 240], fill="#FFFFFF", outline="#CBD5E1")
    draw.text((42, 100), "Monthly Active Users", fill="#0F172A", font=font_md)
    draw.text((42, 140), "Total Revenue Growth", fill="#334155", font=font_md)

    # Card 2
    draw.rectangle([404, 80, 776, 240], fill="#FFFFFF", outline="#CBD5E1")
    draw.text((422, 100), "Pending Approvals", fill="#0F172A", font=font_md)
    draw.text((422, 140), "System Status Healthy", fill="#059669", font=font_md)
    return img


def _make_desktop_wpf_frame(width: int = 800, height: int = 500) -> Image.Image:
    """Simulate a .NET WPF / Java Swing desktop dialog with toolbar and form fields."""
    img = Image.new("RGB", (width, height), "#ECEFF1")
    draw = ImageDraw.Draw(img)
    font_md = load_font(15)

    # Window title bar & menu
    draw.rectangle([0, 0, width, 36], fill="#0078D4")
    draw.text((14, 8), "Customer Order Manager - WPF", fill="#FFFFFF", font=font_md)

    # GroupBox panel
    draw.rectangle([24, 60, 776, 360], fill="#FFFFFF", outline="#90A4AE")
    draw.text((40, 80), "Account Number", fill="#212121", font=font_md)
    draw.rectangle([200, 76, 460, 106], fill="#FAFAFA", outline="#78909C")
    draw.text((210, 82), "ACCT-90421", fill="#111111", font=font_md)

    draw.text((40, 130), "Billing Address", fill="#212121", font=font_md)
    draw.rectangle([200, 126, 560, 156], fill="#FAFAFA", outline="#78909C")
    draw.text((210, 132), "742 Evergreen Terrace", fill="#111111", font=font_md)

    # Action buttons
    draw.rectangle([520, 390, 640, 428], fill="#0078D4")
    draw.text((548, 400), "Save", fill="#FFFFFF", font=font_md)
    draw.rectangle([656, 390, 776, 428], fill="#E0E0E0", outline="#BDBDBD")
    draw.text((682, 400), "Cancel", fill="#212121", font=font_md)
    return img


def _make_legacy_sap_frame(width: int = 800, height: int = 500) -> Image.Image:
    """Simulate a Legacy SAP GUI / Oracle Forms screen with classic grey-blue chrome."""
    img = Image.new("RGB", (width, height), "#DFDFDF")
    draw = ImageDraw.Draw(img)
    font_md = load_font(15)

    # Classic SAP title & toolbar
    draw.rectangle([0, 0, width, 40], fill="#355C7D")
    draw.text((16, 10), "SAP Easy Access - VA01 Create Sales Order", fill="#FFFFFF", font=font_md)

    # Form grid
    draw.rectangle([20, 60, 780, 320], fill="#F0F0F0", outline="#808080")
    draw.text((36, 84), "Order Type:", fill="#000000", font=font_md)
    draw.rectangle([180, 80, 320, 108], fill="#FFFFFF", outline="#666666")
    draw.text((190, 85), "Standard Order", fill="#000000", font=font_md)

    draw.text((36, 134), "Sales Organization:", fill="#000000", font=font_md)
    draw.rectangle([180, 130, 320, 158], fill="#FFFFFF", outline="#666666")
    draw.text((190, 135), "US West 1000", fill="#000000", font=font_md)

    draw.text((36, 184), "Distribution Channel:", fill="#000000", font=font_md)
    draw.rectangle([180, 180, 320, 208], fill="#FFFFFF", outline="#666666")
    draw.text((190, 185), "Direct Wholesale", fill="#000000", font=font_md)
    return img


def _make_vdi_pdf_frame(width: int = 800, height: int = 500) -> Image.Image:
    """Simulate a VDI / PDF viewer document page."""
    img = Image.new("RGB", (width, height), "#525659")
    draw = ImageDraw.Draw(img)
    font_lg = load_font(20)
    font_md = load_font(15)

    # PDF viewer toolbar
    draw.rectangle([0, 0, width, 42], fill="#323639")
    draw.text((20, 11), "Quarterly_Compliance_Report.pdf - Citrix VDI", fill="#E8EAED", font=font_md)

    # White document page centered
    draw.rectangle([100, 60, 700, 470], fill="#FFFFFF")
    draw.text((140, 95), "Executive Compliance Summary", fill="#111111", font=font_lg)
    draw.text((140, 145), "All regional controls passed audit verification.", fill="#222222", font=font_md)
    draw.text((140, 185), "Next scheduled review is Q4 fiscal period.", fill="#222222", font=font_md)
    return img


class TestDiverseAppTypesVisualQA(unittest.TestCase):
    """Test synthetic UI frames across Web, Desktop, Legacy, and VDI/PDF."""

    def test_synthetic_ui_frames_extraction(self) -> None:
        scenarios = [
            (
                "web_react",
                WindowContext(
                    window_id="win-web-1",
                    app_name="Chrome",
                    process_name="chrome.exe",
                    title="Analytics Dashboard - React",
                    dpi_scale=1.0,
                    adapter_type="visual",
                ),
                _make_web_react_frame(),
            ),
            (
                "desktop_wpf",
                WindowContext(
                    window_id="win-wpf-1",
                    app_name="OrderManager",
                    process_name="OrderManager.exe",
                    title="Customer Order Manager - WPF",
                    dpi_scale=1.25,
                    adapter_type="visual",
                ),
                _make_desktop_wpf_frame(),
            ),
            (
                "legacy_sap",
                WindowContext(
                    window_id="win-sap-1",
                    app_name="SAP GUI",
                    process_name="saplogon.exe",
                    title="SAP Easy Access - VA01",
                    dpi_scale=1.0,
                    adapter_type="visual",
                ),
                _make_legacy_sap_frame(),
            ),
            (
                "vdi_pdf",
                WindowContext(
                    window_id="win-vdi-1",
                    app_name="Citrix Viewer",
                    process_name="wfica32.exe",
                    title="Quarterly_Compliance_Report.pdf",
                    dpi_scale=1.5,
                    adapter_type="visual",
                ),
                _make_vdi_pdf_frame(),
            ),
        ]

        adapter = UniversalVisualAdapter(use_frame_diff=False)
        for label, window, img in scenarios:
            with self.subTest(app_type=label):
                self.assertTrue(adapter.supports_window(window))
                blocks = adapter.extract_blocks(window, frame_bytes=_encode_png(img))
                self.assertGreater(
                    len(blocks),
                    0,
                    f"Expected >=1 detected text blocks for {label}",
                )
                self.assertIn(window.window_id, adapter.last_frame_hashes)
                for blk in blocks:
                    self.assertGreater(blk.bbox.width, 0)
                    self.assertGreater(blk.bbox.height, 0)
                    self.assertTrue(blk.text_color.startswith("#"))
                    self.assertTrue(blk.bg_color.startswith("#"))

    def test_accelerator_adapters_fallback_on_visual_frame(self) -> None:
        dom_adapter = DOMAcceleratorAdapter()
        acc_adapter = OSAccessibilityAdapter()

        web_win = WindowContext(
            window_id="win-electron-dom",
            app_name="Electron App",
            process_name="electron.exe",
            title="Workspace",
            adapter_type="dom",
        )
        wpf_win = WindowContext(
            window_id="win-swing-acc",
            app_name="Java Swing",
            process_name="javaw.exe",
            title="Inventory",
            adapter_type="accessibility",
        )

        self.assertTrue(dom_adapter.supports_window(web_win))
        self.assertTrue(acc_adapter.supports_window(wpf_win))

        dom_blocks = dom_adapter.extract_blocks(
            web_win, frame_bytes=_encode_png(_make_web_react_frame())
        )
        acc_blocks = acc_adapter.extract_blocks(
            wpf_win, frame_bytes=_encode_png(_make_desktop_wpf_frame())
        )
        self.assertGreater(len(dom_blocks), 0)
        self.assertGreater(len(acc_blocks), 0)


class TestFrameDiffingVisualQA(unittest.TestCase):
    """Test frame-diffing on unchanged frames, popups/dropdowns, and scrolling."""

    def test_unchanged_frame_produces_zero_delta_blocks(self) -> None:
        adapter = UniversalVisualAdapter(use_frame_diff=True)
        window = WindowContext(
            window_id="diff-unchanged",
            app_name="SAP GUI",
            process_name="saplogon.exe",
            title="SAP Static",
        )
        frame_bytes = _encode_png(_make_legacy_sap_frame())

        first_blocks = adapter.extract_blocks(window, frame_bytes=frame_bytes)
        self.assertGreater(len(first_blocks), 0)

        second_blocks = adapter.extract_blocks(window, frame_bytes=frame_bytes)
        self.assertEqual(second_blocks, [])

        differ = FrameDiffer()
        regions, _ = differ.diff(_make_legacy_sap_frame(), _make_legacy_sap_frame())
        self.assertEqual(regions, [])

    def test_popup_dropdown_overlay_localizes_delta(self) -> None:
        base = _make_web_react_frame()
        with_popup = base.copy()
        draw = ImageDraw.Draw(with_popup)
        font_md = load_font(15)

        # Draw dropdown menu in bottom-right area (x=540..760, y=56..210)
        draw.rectangle([540, 56, 760, 210], fill="#FFFFFF", outline="#94A3B8")
        draw.text((556, 72), "Download CSV", fill="#0F172A", font=font_md)
        draw.text((556, 112), "Download PDF", fill="#0F172A", font=font_md)
        draw.text((556, 152), "Share Link", fill="#0F172A", font=font_md)

        differ = FrameDiffer()
        regions, _ = differ.diff(base, with_popup)
        self.assertGreater(len(regions), 0)
        for reg in regions:
            # Changed region should be localized around the popup, not full screen
            self.assertLess(reg.width * reg.height, 800 * 500 * 0.35)
            self.assertGreaterEqual(reg.x, 500)

        # Verify adapter with ocr_hints returns only popup blocks on second frame
        header_hint = TextBlock(
            block_id="hdr",
            text="Analytics Dashboard",
            bbox=BoundingBox(x=24, y=16, width=180, height=24),
        )
        popup_hint = TextBlock(
            block_id="popup_1",
            text="Download CSV",
            bbox=BoundingBox(x=556, y=72, width=140, height=22),
        )
        adapter = UniversalVisualAdapter(use_frame_diff=True)
        win = WindowContext(
            window_id="diff-popup",
            app_name="Chrome",
            process_name="chrome.exe",
            title="Dashboard",
        )
        first = adapter.extract_blocks(
            win, frame_bytes=_encode_png(base, ocr_hints=[header_hint])
        )
        self.assertEqual([b.block_id for b in first], ["hdr"])

        second = adapter.extract_blocks(
            win, frame_bytes=_encode_png(with_popup, ocr_hints=[header_hint, popup_hint])
        )
        self.assertEqual([b.block_id for b in second], ["popup_1"])

    def test_scrolling_viewport_excludes_static_header(self) -> None:
        font_md = load_font(15)

        def _render_scrolled_list(scroll_offset: int) -> Image.Image:
            img = Image.new("RGB", (800, 500), "#FFFFFF")
            draw = ImageDraw.Draw(img)
            # Static header (y=0..60)
            draw.rectangle([0, 0, 800, 60], fill="#1E293B")
            draw.text((24, 20), "Static Application Header", fill="#FFFFFF", font=font_md)

            # Scrollable rows inside y=80..480
            for idx in range(5):
                row_y = 100 + idx * 70 - scroll_offset
                if 70 <= row_y <= 450:
                    draw.rectangle([40, row_y, 740, row_y + 44], fill="#F8FAFC", outline="#CBD5E1")
                    draw.text((56, row_y + 12), f"Invoice Row #{idx + 1}", fill="#0F172A", font=font_md)
            return img

        frame_top = _render_scrolled_list(scroll_offset=0)
        frame_scrolled = _render_scrolled_list(scroll_offset=35)

        differ = FrameDiffer()
        regions, _ = differ.diff(frame_top, frame_scrolled)
        self.assertGreater(len(regions), 0)
        # Static header (y=0..60) must remain outside detected changed regions
        for reg in regions:
            self.assertGreaterEqual(reg.y, 60)


class TestDPIScalingAndOverlayVisualQA(unittest.TestCase):
    """Test multi-monitor DPI scaling, transparent RGBA rendering, and headless lifecycle."""

    def test_multi_monitor_dpi_scaling(self) -> None:
        block = TranslatedBlock(
            block_id="dpi-blk-1",
            source_text="Save",
            translated_text="Guardar",
            bbox=BoundingBox(x=40, y=40, width=320, height=90),
            font_size=14,
            text_color="#111111",
            bg_color="#FFFFFF",
            direction="LTR",
        )

        matcher = TypographyMatcher()
        renderer = OverlayRenderer(typography=matcher)
        base_img = Image.new("RGB", (400, 200), "#ECEFF1")

        fitted_sizes: dict[float, int] = {}
        for scale in (1.0, 1.5, 2.0):
            fitted = matcher.fit_block(block, dpi_scale=scale)
            fitted_sizes[scale] = fitted.font_size

            cmds = build_overlay_commands([block], dpi_scale=scale, typography=matcher)
            self.assertEqual(len(cmds), 1)
            self.assertEqual(cmds[0]["dpi_scale"], scale)
            self.assertEqual(cmds[0]["font_size"], fitted.font_size)

            rendered = renderer.render(base_img, [block], dpi_scale=scale)
            self.assertEqual(rendered.size, (400, 200))
            self.assertEqual(rendered.mode, "RGB")

        self.assertEqual(fitted_sizes[1.0], 14)
        self.assertEqual(fitted_sizes[1.5], 21)
        self.assertEqual(fitted_sizes[2.0], 28)

    def test_transparent_rgba_overlay_rendering(self) -> None:
        block = TranslatedBlock(
            block_id="rgba-blk-1",
            source_text="Hello",
            translated_text="Hola",
            bbox=BoundingBox(x=100, y=80, width=160, height=40),
            font_size=14,
            text_color="#111111",
            bg_color="#FFFFFF",
            direction="LTR",
        )
        renderer = OverlayRenderer()
        overlay = renderer.render(None, [block], dpi_scale=1.0, canvas_size=(400, 300))

        self.assertEqual(overlay.mode, "RGBA")
        self.assertEqual(overlay.size, (400, 300))

        # Pixel far outside the block must remain fully transparent
        self.assertEqual(overlay.getpixel((10, 10))[3], 0)
        # Pixel inside the block must be opaque
        self.assertEqual(overlay.getpixel((150, 100))[3], 255)

    def test_click_through_headless_lifecycle(self) -> None:
        overlay = ClickThroughOverlay(width=1920, height=1080, headless=True)
        started = overlay.start()
        self.assertFalse(started)
        self.assertFalse(overlay.is_active)

        block = TranslatedBlock(
            block_id="hl-1",
            source_text="Submit",
            translated_text="Enviar",
            bbox=BoundingBox(x=20, y=20, width=120, height=32),
            font_size=14,
        )
        cmds = overlay.update_from_blocks([block], dpi_scale=1.5)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(len(overlay.last_commands), 1)
        self.assertEqual(overlay.last_commands[0]["dpi_scale"], 1.5)

        overlay.clear()
        self.assertEqual(overlay.last_commands, [])

        overlay.close()
        self.assertFalse(overlay.is_active)


class TestLiveServerFrameE2E(unittest.TestCase):
    """End-to-end test against live server at http://127.0.0.1:8015."""

    def test_post_translate_frame_e2e(self) -> None:
        synthetic_img = _make_legacy_sap_frame(width=800, height=500)
        png_bytes = _encode_png(synthetic_img)
        image_b64 = base64.b64encode(png_bytes).decode("ascii")

        payload = {
            "window": {
                "window_id": f"qa-e2e-{uuid.uuid4().hex[:8]}",
                "app_name": "SAP GUI",
                "process_name": "saplogon.exe",
                "title": "SAP Easy Access - VA01 Create Sales Order",
                "dpi_scale": 1.5,
                "adapter_type": "visual",
            },
            "target_lang": "es",
            "source_lang": "en",
            "image_base64": image_b64,
        }
        req = urllib.request.Request(
            f"{LIVE_SERVER_URL}/api/v1/translate/frame",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = resp.status
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            self.fail(f"Failed to reach live server at {LIVE_SERVER_URL}: {exc}")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertEqual(status, 200)
        self.assertEqual(body.get("target_lang"), "es")
        self.assertEqual(body.get("adapter_used"), "universal_visual")
        self.assertIsInstance(body.get("blocks"), list)
        self.assertGreater(len(body["blocks"]), 0)
        self.assertGreater(elapsed_ms, 0.0)

        overlay_b64 = body.get("overlay_image_base64", "")
        self.assertIsInstance(overlay_b64, str)
        self.assertGreater(len(overlay_b64), 0)

        decoded_bytes = base64.b64decode(overlay_b64, validate=True)
        with Image.open(io.BytesIO(decoded_bytes)) as out_img:
            out_img.load()
            self.assertEqual(out_img.format, "PNG")
            self.assertEqual(out_img.size, (800, 500))


if __name__ == "__main__":
    unittest.main()
