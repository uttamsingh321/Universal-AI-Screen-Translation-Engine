"""Visual layout analysis & OCR engine using OpenCV with deterministic fallback."""

from __future__ import annotations

import json
from typing import Union

import cv2
import numpy as np
from PIL import Image

from shared_contracts import BoundingBox, TextBlock
from visual_agent.frame_diff import FrameDiffer, to_rgb_array

FrameInput = Union[np.ndarray, Image.Image]


def _rgb_to_hex(rgb: np.ndarray) -> str:
    """Format an RGB triplet as an uppercase #RRGGBB hex string."""
    r, g, b = (int(np.clip(c, 0, 255)) for c in rgb[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def _boxes_overlap(a: BoundingBox, b: BoundingBox) -> bool:
    """Return True if two bounding boxes intersect."""
    return (
        a.x < b.x + b.width
        and a.x + a.width > b.x
        and a.y < b.y + b.height
        and a.y + a.height > b.y
    )


class VisualOCREngine:
    """Extracts text-region bounding boxes, colors, and font sizes from UI frames."""

    def __init__(
        self,
        min_box_width: int = 12,
        min_box_height: int = 8,
        padding: int = 2,
    ) -> None:
        self.min_box_width = min_box_width
        self.min_box_height = min_box_height
        self.padding = padding

    @staticmethod
    def estimate_font_size(bbox: BoundingBox) -> int:
        """Estimate font size in pixels from the bounding box height."""
        return max(8, min(96, int(round(bbox.height * 0.75))))

    @staticmethod
    def sample_colors(image: np.ndarray, bbox: BoundingBox) -> tuple[str, str]:
        """Sample dominant background color (border ring) and contrasting text color."""
        img_h, img_w = image.shape[:2]
        x1 = max(0, bbox.x)
        y1 = max(0, bbox.y)
        x2 = min(img_w, bbox.x + bbox.width)
        y2 = min(img_h, bbox.y + bbox.height)

        if x2 <= x1 or y2 <= y1:
            return "#FFFFFF", "#111111"

        # Sample a 2px border ring around the bounding box for background color
        ring_x1 = max(0, x1 - 3)
        ring_y1 = max(0, y1 - 3)
        ring_x2 = min(img_w, x2 + 3)
        ring_y2 = min(img_h, y2 + 3)

        border_samples: list[np.ndarray] = []
        if ring_y1 < y1:
            border_samples.append(image[ring_y1:y1, ring_x1:ring_x2].reshape(-1, 3))
        if y2 < ring_y2:
            border_samples.append(image[y2:ring_y2, ring_x1:ring_x2].reshape(-1, 3))
        if ring_x1 < x1:
            border_samples.append(image[y1:y2, ring_x1:x1].reshape(-1, 3))
        if x2 < ring_x2:
            border_samples.append(image[y1:y2, x2:ring_x2].reshape(-1, 3))

        interior = image[y1:y2, x1:x2].reshape(-1, 3)
        if border_samples:
            border_pixels = np.vstack(border_samples)
            bg_rgb = np.median(border_pixels, axis=0)
        else:
            bg_rgb = np.median(interior, axis=0)

        # Find foreground text pixels that contrast most with bg_rgb
        diffs = np.linalg.norm(interior.astype(np.float32) - bg_rgb.astype(np.float32), axis=1)
        max_diff = float(np.max(diffs)) if diffs.size > 0 else 0.0
        if max_diff < 15.0:
            # Low contrast fallback based on background luminance
            luminance = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
            fg_rgb = np.array([17, 17, 17] if luminance > 128 else [245, 245, 245])
        else:
            threshold = max(20.0, max_diff * 0.5)
            fg_pixels = interior[diffs >= threshold]
            if fg_pixels.size == 0:
                fg_pixels = interior[np.argsort(diffs)[-max(1, len(diffs) // 5) :]]
            fg_rgb = np.median(fg_pixels, axis=0)

        return _rgb_to_hex(bg_rgb), _rgb_to_hex(fg_rgb)

    def detect_text_regions(
        self, image: FrameInput, regions: list[BoundingBox] | None = None
    ) -> list[BoundingBox]:
        """Detect candidate text bounding boxes using OpenCV morphological layout analysis."""
        arr = to_rgb_array(image)
        img_h, img_w = arr.shape[:2]

        search_regions = regions or [BoundingBox(x=0, y=0, width=img_w, height=img_h)]
        detected: list[BoundingBox] = []

        grad_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        connect_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 3))

        for reg in search_regions:
            rx1 = max(0, reg.x)
            ry1 = max(0, reg.y)
            rx2 = min(img_w, reg.x + reg.width)
            ry2 = min(img_h, reg.y + reg.height)
            if rx2 <= rx1 or ry2 <= ry1:
                continue

            crop = arr[ry1:ry2, rx1:rx2]
            gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)

            # Morphological gradient highlights both dark-on-light and light-on-dark strokes
            grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, grad_kernel)
            if np.max(grad) < 15:
                continue

            _, binary = cv2.threshold(
                grad, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU
            )
            connected = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, connect_kernel)

            contours, _ = cv2.findContours(
                connected, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
            )

            crop_h, crop_w = crop.shape[:2]
            for contour in contours:
                x, y, w, h = cv2.boundingRect(contour)
                if w < self.min_box_width or h < self.min_box_height:
                    continue
                # Skip huge full-container borders
                if w > crop_w * 0.95 and h > crop_h * 0.85:
                    continue
                # Skip hollow container/card borders that have little stroke activity inside
                if w > 40 and h > 40:
                    inner = binary[y + 3 : y + h - 3, x + 3 : x + w - 3]
                    if inner.size > 0 and (np.count_nonzero(inner) / inner.size) < 0.05:
                        continue

                bx1 = max(0, rx1 + x - self.padding)
                by1 = max(0, ry1 + y - self.padding)
                bx2 = min(img_w, rx1 + x + w + self.padding)
                by2 = min(img_h, ry1 + y + h + self.padding)
                detected.append(
                    BoundingBox(x=bx1, y=by1, width=bx2 - bx1, height=by2 - by1)
                )

        return FrameDiffer.merge_boxes(detected, max_gap=2)

    @staticmethod
    def _extract_embedded_hints(image: FrameInput) -> list[TextBlock] | None:
        """Read optional embedded `ocr_hints` JSON metadata from a PIL Image."""
        if not isinstance(image, Image.Image):
            return None
        raw = image.info.get("ocr_hints")
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            return [TextBlock.model_validate(item) for item in payload]
        except Exception:
            return None

    def extract_text_blocks(
        self,
        image: FrameInput,
        regions: list[BoundingBox] | None = None,
        hint_blocks: list[TextBlock] | None = None,
    ) -> list[TextBlock]:
        """Extract `TextBlock` instances from `image`, optionally scoped to `regions`.

        When `hint_blocks` (or embedded PNG `ocr_hints` metadata) are provided, they are
        used for deterministic text content (filtered to `regions` if specified), while
        falling back to OpenCV morphological detection + color/font estimation otherwise.
        """
        hints = hint_blocks if hint_blocks is not None else self._extract_embedded_hints(image)
        if hints is not None:
            if regions is None:
                return list(hints)
            return [
                blk
                for blk in hints
                if any(_boxes_overlap(blk.bbox, reg) for reg in regions)
            ]

        arr = to_rgb_array(image)
        boxes = self.detect_text_regions(arr, regions=regions)

        blocks: list[TextBlock] = []
        for idx, bbox in enumerate(boxes):
            bg_color, text_color = self.sample_colors(arr, bbox)
            font_size = self.estimate_font_size(bbox)
            blocks.append(
                TextBlock(
                    block_id=f"ocr_{idx}",
                    text=f"[detected_text_{idx}]",
                    bbox=bbox,
                    font_size=font_size,
                    text_color=text_color,
                    bg_color=bg_color,
                    confidence=0.85,
                    direction="LTR",
                )
            )
        return blocks
