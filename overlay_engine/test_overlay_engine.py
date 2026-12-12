"""Unit tests for the overlay_engine package."""

from __future__ import annotations

import json
import unittest

import numpy as np
from PIL import Image, ImageDraw

from overlay_engine import (
    BackgroundInpainter,
    ClickThroughOverlay,
    OverlayRenderer,
    TypographyMatcher,
    build_overlay_commands,
    contrast_ratio,
    pick_contrast_color,
)
from shared_contracts import BoundingBox, TranslatedBlock


def _make_block(
    block_id: str = "b1",
    source_text: str = "Save",
    translated_text: str = "Guardar",
    x: int = 20,
    y: int = 20,
    width: int = 120,
    height: int = 36,
    font_size: int = 16,
    text_color: str = "#111111",
    bg_color: str = "#EEEEEE",
    direction: str = "LTR",
) -> TranslatedBlock:
    return TranslatedBlock(
        block_id=block_id,
        source_text=source_text,
        translated_text=translated_text,
        bbox=BoundingBox(x=x, y=y, width=width, height=height),
        font_size=font_size,
        text_color=text_color,
        bg_color=bg_color,
        direction=direction,  # type: ignore[arg-type]
    )


class TestBackgroundInpainter(unittest.TestCase):
    def test_inpaint_masks_original_text_and_preserves_outside(self) -> None:
        img = Image.new("RGB", (200, 100), (240, 240, 240))
        draw = ImageDraw.Draw(img)
        # Draw dark "original text" inside the bounding box.
        draw.rectangle([30, 30, 110, 50], fill=(10, 10, 10))
        # Draw a blue marker far outside the box.
        draw.rectangle([170, 70, 190, 90], fill=(0, 80, 220))

        block = _make_block(x=25, y=25, width=90, height=30, bg_color="#F0F0F0")
        inpainter = BackgroundInpainter(padding=2, edge_blend=True, blend_radius=3)
        out = inpainter.inpaint_blocks(img, [block])

        arr = np.asarray(out)
        # Center of the original dark rectangle should now match bg_color (#F0F0F0 = 240).
        center_px = arr[40, 70]
        self.assertTrue(np.allclose(center_px, [240, 240, 240], atol=2))
        # Far outside marker should remain untouched.
        outside_px = arr[80, 180]
        self.assertTrue(np.allclose(outside_px, [0, 80, 220], atol=0))

    def test_inpaint_no_blend_on_rgba(self) -> None:
        img = Image.new("RGBA", (100, 80), (0, 0, 0, 0))
        block = _make_block(x=10, y=10, width=40, height=20, bg_color="#1E293B")
        inpainter = BackgroundInpainter(padding=1, edge_blend=False)
        out = inpainter.inpaint_block(img, block)

        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((25, 20)), (30, 41, 59, 255))
        self.assertEqual(out.getpixel((0, 0)), (0, 0, 0, 0))


class TestTypographyMatcher(unittest.TestCase):
    def test_scales_down_wide_text(self) -> None:
        matcher = TypographyMatcher(min_font_size=8)
        block = _make_block(
            translated_text="Configuration Settings Panel Extended",
            width=90,
            height=28,
            font_size=22,
        )
        fitted = matcher.fit_block(block, dpi_scale=1.0)
        self.assertLess(fitted.font_size, 22)
        self.assertGreaterEqual(fitted.font_size, 8)
        self.assertLessEqual(fitted.total_width, block.bbox.width)

    def test_dpi_scaling_increases_font_size_when_room_available(self) -> None:
        matcher = TypographyMatcher(min_font_size=8)
        block = _make_block(
            translated_text="OK",
            width=200,
            height=80,
            font_size=14,
        )
        fit_1x = matcher.fit_block(block, dpi_scale=1.0)
        fit_2x = matcher.fit_block(block, dpi_scale=2.0)
        self.assertEqual(fit_1x.font_size, 14)
        self.assertEqual(fit_2x.font_size, 28)

    def test_wraps_multiline_text(self) -> None:
        matcher = TypographyMatcher(min_font_size=8)
        block = _make_block(
            translated_text="This is a long translated sentence that must wrap cleanly",
            width=120,
            height=90,
            font_size=14,
        )
        fitted = matcher.fit_block(block, dpi_scale=1.0)
        self.assertGreater(len(fitted.lines), 1)
        self.assertLessEqual(fitted.total_width, block.bbox.width)

    def test_contrast_color_selection(self) -> None:
        # Low-contrast dark text on dark background should flip to white.
        chosen_on_dark = pick_contrast_color("#222222", "#101010")
        self.assertEqual(chosen_on_dark, "#FFFFFF")
        self.assertGreaterEqual(contrast_ratio(chosen_on_dark, "#101010"), 4.5)

        # Low-contrast light text on white background should flip to dark.
        chosen_on_light = pick_contrast_color("#F5F5F5", "#FFFFFF")
        self.assertEqual(chosen_on_light, "#111111")
        self.assertGreaterEqual(contrast_ratio(chosen_on_light, "#FFFFFF"), 4.5)

        # Already high-contrast custom color should be preserved.
        self.assertEqual(pick_contrast_color("#003366", "#FFFFFF"), "#003366")

    def test_ltr_and_rtl_alignment(self) -> None:
        matcher = TypographyMatcher()
        ltr_block = _make_block(translated_text="Settings", direction="LTR")
        rtl_block = _make_block(translated_text="الإعدادات", direction="RTL")

        fit_ltr = matcher.fit_block(ltr_block)
        fit_rtl = matcher.fit_block(rtl_block)
        self.assertEqual(fit_ltr.alignment, "left")
        self.assertEqual(fit_ltr.direction, "LTR")
        self.assertEqual(fit_rtl.alignment, "right")
        self.assertEqual(fit_rtl.direction, "RTL")


class TestOverlayRenderer(unittest.TestCase):
    def test_render_on_synthetic_frame(self) -> None:
        base = Image.new("RGB", (320, 160), (255, 255, 255))
        draw = ImageDraw.Draw(base)
        draw.text((25, 25), "Original Text", fill=(0, 0, 0))

        blocks = [
            _make_block(
                block_id="b_ltr",
                translated_text="Texto Nuevo",
                x=20,
                y=20,
                width=140,
                height=36,
                bg_color="#E2E8F0",
                text_color="#0F172A",
                direction="LTR",
            ),
            _make_block(
                block_id="b_rtl",
                translated_text="مرحبا",
                x=180,
                y=20,
                width=110,
                height=36,
                bg_color="#1E293B",
                text_color="#1E293B",  # intentionally poor contrast to test auto-fix
                direction="RTL",
            ),
        ]

        renderer = OverlayRenderer()
        rendered = renderer.render(base, blocks, dpi_scale=1.0)
        self.assertEqual(rendered.size, (320, 160))
        self.assertEqual(rendered.mode, "RGB")

        # Verify RTL region was painted with dark bg (#1E293B = 30, 41, 59) and high-contrast text.
        rtl_crop = np.asarray(rendered.crop((180, 20, 290, 56)))
        self.assertGreater(rtl_crop.max(), 200)  # white text pixels rendered on dark bg

    def test_render_transparent_rgba_overlay(self) -> None:
        blocks = [
            _make_block(
                block_id="b_overlay",
                translated_text="Overlay",
                x=30,
                y=30,
                width=100,
                height=32,
                bg_color="#FFFFFF",
                text_color="#111111",
            )
        ]
        renderer = OverlayRenderer()
        overlay = renderer.render(None, blocks, dpi_scale=1.25, canvas_size=(200, 100))

        self.assertEqual(overlay.mode, "RGBA")
        self.assertEqual(overlay.size, (200, 100))
        # Outside region remains fully transparent.
        self.assertEqual(overlay.getpixel((5, 5))[3], 0)
        # Inside region is opaque.
        self.assertEqual(overlay.getpixel((50, 45))[3], 255)

    def test_build_overlay_commands_json_serializable(self) -> None:
        blocks = [
            _make_block(block_id="cmd1", translated_text="Save", direction="LTR"),
            _make_block(block_id="cmd2", translated_text="حفظ", direction="RTL", bg_color="#000000"),
        ]
        commands = build_overlay_commands(blocks, dpi_scale=1.5)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0]["alignment"], "left")
        self.assertEqual(commands[1]["alignment"], "right")
        self.assertEqual(commands[1]["text_color"], "#FFFFFF")
        self.assertEqual(commands[0]["dpi_scale"], 1.5)

        serialized = json.dumps(commands)
        self.assertIn("cmd1", serialized)


class TestClickThroughOverlay(unittest.TestCase):
    def test_headless_mode_lifecycle(self) -> None:
        overlay = ClickThroughOverlay(width=800, height=600, headless=True)
        started = overlay.start()
        self.assertFalse(started)
        self.assertFalse(overlay.is_active)

        blocks = [_make_block(block_id="h1", translated_text="Hello")]
        cmds = overlay.update_from_blocks(blocks, dpi_scale=1.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(len(overlay.last_commands), 1)

        overlay.clear()
        self.assertEqual(overlay.last_commands, [])
        overlay.close()


if __name__ == "__main__":
    unittest.main()
