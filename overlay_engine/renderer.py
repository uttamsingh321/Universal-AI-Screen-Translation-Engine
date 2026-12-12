"""Overlay image renderer and structured command builder."""

from __future__ import annotations

from typing import Any, Sequence

from PIL import Image, ImageDraw

from overlay_engine.inpaint import BackgroundInpainter, parse_hex_color
from overlay_engine.typography import TypographyMatcher, has_cjk, load_font
from shared_contracts import TranslatedBlock


def _infer_canvas_size(blocks: Sequence[TranslatedBlock]) -> tuple[int, int]:
    if not blocks:
        return (1, 1)
    max_x = max(b.bbox.x + b.bbox.width for b in blocks)
    max_y = max(b.bbox.y + b.bbox.height for b in blocks)
    return (max(1, max_x), max(1, max_y))


def build_overlay_commands(
    blocks: Sequence[TranslatedBlock],
    dpi_scale: float = 1.0,
    typography: TypographyMatcher | None = None,
) -> list[dict[str, Any]]:
    """Build structured JSON-serializable overlay instructions for click-through rendering."""
    matcher = typography or TypographyMatcher()
    commands: list[dict[str, Any]] = []
    for block in blocks:
        fitted = matcher.fit_block(block, dpi_scale=dpi_scale)
        commands.append(
            {
                "block_id": block.block_id,
                "x": block.bbox.x,
                "y": block.bbox.y,
                "width": block.bbox.width,
                "height": block.bbox.height,
                "text": "\n".join(fitted.lines),
                "lines": list(fitted.lines),
                "font_size": fitted.font_size,
                "line_height": fitted.line_height,
                "text_color": fitted.text_color,
                "bg_color": block.bg_color,
                "direction": fitted.direction,
                "alignment": fitted.alignment,
                "dpi_scale": float(dpi_scale),
                "source_tier": block.source_tier,
                "glossary_applied": block.glossary_applied,
            }
        )
    return commands


class OverlayRenderer:
    """Inpaints source text regions and renders translated text onto an image or RGBA layer."""

    def __init__(
        self,
        inpainter: BackgroundInpainter | None = None,
        typography: TypographyMatcher | None = None,
    ) -> None:
        self.inpainter = inpainter or BackgroundInpainter()
        self.typography = typography or TypographyMatcher()

    def render(
        self,
        base_image: Image.Image | None,
        blocks: Sequence[TranslatedBlock],
        dpi_scale: float = 1.0,
        canvas_size: tuple[int, int] | None = None,
    ) -> Image.Image:
        """Render translated blocks onto base_image or a new transparent RGBA overlay."""
        if base_image is None:
            size = canvas_size or _infer_canvas_size(blocks)
            canvas = Image.new("RGBA", size, (0, 0, 0, 0))
            preserve_mode = "RGBA"
        else:
            preserve_mode = base_image.mode
            canvas = base_image.convert("RGBA") if base_image.mode != "RGBA" else base_image.copy()

        if not blocks:
            return canvas if canvas.mode == preserve_mode else canvas.convert(preserve_mode)

        canvas = self.inpainter.inpaint_blocks(canvas, blocks)
        draw = ImageDraw.Draw(canvas)

        for block in blocks:
            fitted = self.typography.fit_block(block, dpi_scale=dpi_scale)
            font = load_font(fitted.font_size, cjk=has_cjk(block.translated_text))
            rgb = parse_hex_color(fitted.text_color, (17, 17, 17))
            fill = (*rgb, 255)

            pad = self.typography.inner_padding
            avail_h = max(1, block.bbox.height - 2 * pad)
            y_offset = max(0, (avail_h - fitted.total_height) // 2)
            cursor_y = block.bbox.y + pad + y_offset

            for line in fitted.lines:
                if cursor_y >= block.bbox.y + block.bbox.height:
                    break
                if fitted.alignment == "right":
                    line_bbox = font.getbbox(line) if line else (0, 0, 0, 0)
                    line_w = max(0, int(line_bbox[2] - line_bbox[0]))
                    cursor_x = max(block.bbox.x + pad, block.bbox.x + block.bbox.width - pad - line_w)
                else:
                    cursor_x = block.bbox.x + pad

                draw.text((cursor_x, cursor_y), line, font=font, fill=fill)
                cursor_y += fitted.line_height

        if preserve_mode != "RGBA":
            return canvas.convert(preserve_mode)
        return canvas
