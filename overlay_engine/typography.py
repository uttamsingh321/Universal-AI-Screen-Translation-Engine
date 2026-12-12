"""Typography matching, contrast selection, wrapping, and DPI scaling."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from PIL import ImageFont

from overlay_engine.inpaint import parse_hex_color
from shared_contracts import BoundingBox, TranslatedBlock

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\tahoma.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

_CJK_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)


def has_cjk(text: str) -> bool:
    """Return True if text contains CJK Unified Ideographs."""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


@lru_cache(maxsize=128)
def load_font(size: int, cjk: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a TrueType font at the given pixel size, preferring CJK fonts when needed."""
    clamped = max(1, int(size))
    candidates = (_CJK_FONT_CANDIDATES + _FONT_CANDIDATES) if cjk else _FONT_CANDIDATES
    for font_path in candidates:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=clamped)
            except OSError:
                continue
    return ImageFont.load_default(size=clamped)


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two hex colors."""
    l1 = _relative_luminance(parse_hex_color(fg_hex, (17, 17, 17)))
    l2 = _relative_luminance(parse_hex_color(bg_hex, (255, 255, 255)))
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def pick_contrast_color(
    preferred_color: str,
    bg_color: str,
    min_ratio: float = 4.5,
) -> str:
    """Return preferred_color if it has enough contrast, else high-contrast dark/light."""
    if contrast_ratio(preferred_color, bg_color) >= min_ratio:
        return preferred_color
    dark = "#111111"
    light = "#FFFFFF"
    return dark if contrast_ratio(dark, bg_color) >= contrast_ratio(light, bg_color) else light


@dataclass(frozen=True)
class FittedTypography:
    """Computed typography layout for rendering a TranslatedBlock."""

    font_size: int
    text_color: str
    lines: list[str]
    alignment: Literal["left", "right"]
    direction: Literal["LTR", "RTL"]
    line_height: int
    total_width: int
    total_height: int


class TypographyMatcher:
    """Computes optimal font size, wrapping, alignment, and contrast for TranslatedBlocks."""

    def __init__(
        self,
        min_font_size: int = 8,
        inner_padding: int = 2,
        line_spacing: float = 1.15,
        min_contrast_ratio: float = 4.5,
    ) -> None:
        self.min_font_size = max(4, int(min_font_size))
        self.inner_padding = max(0, int(inner_padding))
        self.line_spacing = max(1.0, float(line_spacing))
        self.min_contrast_ratio = float(min_contrast_ratio)

    def _measure_text(
        self, text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    ) -> tuple[int, int]:
        if not text:
            return (0, 0)
        bbox = font.getbbox(text)
        return (max(0, int(bbox[2] - bbox[0])), max(1, int(bbox[3] - bbox[1])))

    def _wrap_text(
        self,
        text: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        max_width: int,
    ) -> list[str]:
        if not text:
            return [""]

        lines: list[str] = []
        for paragraph in text.splitlines() or [""]:
            words = paragraph.split()
            if not words:
                lines.append("")
                continue

            current = ""
            for word in words:
                candidate = word if not current else f"{current} {word}"
                w, _ = self._measure_text(candidate, font)
                if w <= max_width:
                    current = candidate
                    continue

                if current:
                    lines.append(current)
                    current = ""

                # If a single word exceeds max_width, break by characters.
                word_w, _ = self._measure_text(word, font)
                if word_w <= max_width:
                    current = word
                else:
                    chunk = ""
                    for ch in word:
                        test_chunk = chunk + ch
                        cw, _ = self._measure_text(test_chunk, font)
                        if cw <= max_width or not chunk:
                            chunk = test_chunk
                        else:
                            lines.append(chunk)
                            chunk = ch
                    current = chunk

            if current:
                lines.append(current)

        return lines or [""]

    def fit(
        self,
        text: str,
        bbox: BoundingBox,
        base_font_size: int = 14,
        text_color: str = "#111111",
        bg_color: str = "#FFFFFF",
        direction: Literal["LTR", "RTL"] = "LTR",
        dpi_scale: float = 1.0,
    ) -> FittedTypography:
        """Compute optimal font size, wrapped lines, and high-contrast color within bbox."""
        scale = max(0.5, float(dpi_scale))
        target_size = max(self.min_font_size, int(round(base_font_size * scale)))
        max_width = max(1, bbox.width - 2 * self.inner_padding)
        max_height = max(1, bbox.height - 2 * self.inner_padding)

        is_cjk = has_cjk(text)
        effective_line_spacing = max(self.line_spacing, 1.25) if is_cjk else self.line_spacing
        chosen_size = self.min_font_size
        chosen_lines = [text]
        chosen_line_height = max(1, int(round(self.min_font_size * effective_line_spacing)))
        chosen_total_w = 0

        for size in range(target_size, self.min_font_size - 1, -1):
            font = load_font(size, cjk=is_cjk)
            line_h = max(1, int(round(size * effective_line_spacing)))

            # Fast path: single line without wrapping if there are no explicit newlines.
            if "\n" not in text:
                single_w, single_h = self._measure_text(text, font)
                if single_w <= max_width and max(single_h, line_h) <= max_height:
                    chosen_size = size
                    chosen_lines = [text]
                    chosen_line_height = line_h
                    chosen_total_w = single_w
                    break

            wrapped = self._wrap_text(text, font, max_width)
            total_h = len(wrapped) * line_h
            max_line_w = max((self._measure_text(line, font)[0] for line in wrapped), default=0)

            chosen_size = size
            chosen_lines = wrapped
            chosen_line_height = line_h
            chosen_total_w = max_line_w

            if max_line_w <= max_width and total_h <= max_height:
                break

        alignment: Literal["left", "right"] = "right" if direction == "RTL" else "left"
        resolved_color = pick_contrast_color(
            text_color, bg_color, min_ratio=self.min_contrast_ratio
        )
        total_height = len(chosen_lines) * chosen_line_height

        return FittedTypography(
            font_size=chosen_size,
            text_color=resolved_color,
            lines=chosen_lines,
            alignment=alignment,
            direction=direction,
            line_height=chosen_line_height,
            total_width=chosen_total_w,
            total_height=total_height,
        )

    def fit_block(
        self, block: TranslatedBlock, dpi_scale: float = 1.0
    ) -> FittedTypography:
        """Fit typography for a TranslatedBlock."""
        return self.fit(
            text=block.translated_text,
            bbox=block.bbox,
            base_font_size=block.font_size,
            text_color=block.text_color,
            bg_color=block.bg_color,
            direction=block.direction,
            dpi_scale=dpi_scale,
        )
