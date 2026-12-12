"""Background inpainting and masking for translated text regions."""

from __future__ import annotations

from typing import Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw

from shared_contracts import BoundingBox, TranslatedBlock


def parse_hex_color(color: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    """Parse a hex color string (#RGB or #RRGGBB) into an (R, G, B) tuple."""
    if not isinstance(color, str):
        return default
    raw = color.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) >= 6:
        try:
            r = int(raw[0:2], 16)
            g = int(raw[2:4], 16)
            b = int(raw[4:6], 16)
            return (r, g, b)
        except ValueError:
            return default
    return default


class BackgroundInpainter:
    """Masks/inpaints original text inside each BoundingBox using its sampled bg_color."""

    def __init__(
        self,
        padding: int = 2,
        edge_blend: bool = True,
        blend_radius: int = 3,
    ) -> None:
        self.padding = max(0, int(padding))
        self.edge_blend = bool(edge_blend)
        self.blend_radius = max(0, int(blend_radius))

    def _clamped_bounds(
        self, bbox: BoundingBox, img_width: int, img_height: int
    ) -> tuple[int, int, int, int] | None:
        x0 = max(0, bbox.x - self.padding)
        y0 = max(0, bbox.y - self.padding)
        x1 = min(img_width, bbox.x + bbox.width + self.padding)
        y1 = min(img_height, bbox.y + bbox.height + self.padding)
        if x1 <= x0 or y1 <= y0:
            return None
        return (x0, y0, x1, y1)

    def inpaint_region(
        self,
        image: Image.Image,
        bbox: BoundingBox,
        bg_color: str = "#FFFFFF",
    ) -> Image.Image:
        """Inpaint a single bounding box on a copy of the image."""
        result = image.copy()
        return self._inpaint_in_place(result, bbox, bg_color)

    def _inpaint_in_place(
        self,
        image: Image.Image,
        bbox: BoundingBox,
        bg_color: str,
    ) -> Image.Image:
        bounds = self._clamped_bounds(bbox, image.width, image.height)
        if bounds is None:
            return image

        x0, y0, x1, y1 = bounds
        rgb = parse_hex_color(bg_color)
        is_rgba = image.mode == "RGBA"
        fill_color: tuple[int, ...] = (*rgb, 255) if is_rgba else rgb

        if not self.edge_blend or self.blend_radius == 0:
            draw = ImageDraw.Draw(image)
            draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=fill_color)
            return image

        # Build a feathered mask so the core bbox is solidly filled while edges blend smoothly.
        pad_ext = self.blend_radius
        rx0 = max(0, x0 - pad_ext)
        ry0 = max(0, y0 - pad_ext)
        rx1 = min(image.width, x1 + pad_ext)
        ry1 = min(image.height, y1 + pad_ext)

        roi_w = rx1 - rx0
        roi_h = ry1 - ry0
        if roi_w <= 0 or roi_h <= 0:
            return image

        mask = np.zeros((roi_h, roi_w), dtype=np.uint8)
        ix0 = x0 - rx0
        iy0 = y0 - ry0
        ix1 = x1 - rx0
        iy1 = y1 - ry0
        mask[iy0:iy1, ix0:ix1] = 255

        ksize = self.blend_radius * 2 + 1
        blurred_mask = cv2.GaussianBlur(mask, (ksize, ksize), 0)
        # Keep the inner bbox itself fully opaque so original text never bleeds through.
        bx0 = max(0, bbox.x - rx0)
        by0 = max(0, bbox.y - ry0)
        bx1 = min(roi_w, bbox.x + bbox.width - rx0)
        by1 = min(roi_h, bbox.y + bbox.height - ry0)
        if bx1 > bx0 and by1 > by0:
            blurred_mask[by0:by1, bx0:bx1] = 255

        alpha = blurred_mask.astype(np.float32) / 255.0
        alpha = alpha[:, :, np.newaxis]

        roi_arr = np.asarray(image.crop((rx0, ry0, rx1, ry1))).astype(np.float32)
        fill_arr = np.array(fill_color, dtype=np.float32).reshape((1, 1, -1))
        blended = (roi_arr * (1.0 - alpha) + fill_arr * alpha).clip(0, 255).astype(np.uint8)

        blended_img = Image.fromarray(blended, mode=image.mode)
        image.paste(blended_img, (rx0, ry0))
        return image

    def inpaint_block(self, image: Image.Image, block: TranslatedBlock) -> Image.Image:
        """Inpaint the region for a single TranslatedBlock."""
        return self.inpaint_region(image, block.bbox, block.bg_color)

    def inpaint_blocks(
        self, image: Image.Image, blocks: Sequence[TranslatedBlock]
    ) -> Image.Image:
        """Inpaint all TranslatedBlock regions on a copy of the image."""
        target_mode = "RGBA" if image.mode == "RGBA" else "RGB"
        result = image.convert(target_mode) if image.mode != target_mode else image.copy()
        for block in blocks:
            self._inpaint_in_place(result, block.bbox, block.bg_color)
        return result
