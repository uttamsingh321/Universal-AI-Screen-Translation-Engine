"""PlatformAdapter implementations: Universal Visual, DOM, and OS Accessibility."""

from __future__ import annotations

import io
import json
from typing import Any

import numpy as np
from PIL import Image

from shared_contracts import PlatformAdapter, TextBlock, WindowContext
from visual_agent.capture import ScreenCapturer
from visual_agent.frame_diff import FrameDiffer, to_rgb_array
from visual_agent.ocr_engine import VisualOCREngine


def _decode_image_bytes(frame_bytes: bytes) -> Image.Image:
    """Decode raw image bytes into an RGB PIL Image."""
    with Image.open(io.BytesIO(frame_bytes)) as img:
        img.load()
        info = dict(img.info)
        rgb = img.convert("RGB")
        rgb.info.update(info)
        return rgb


def _parse_structured_blocks(frame_bytes: bytes | None) -> list[TextBlock] | None:
    """Attempt to parse JSON-encoded TextBlock payloads from DOM/Accessibility trees."""
    if not frame_bytes:
        return None
    stripped = frame_bytes.lstrip()
    if not (stripped.startswith(b"{") or stripped.startswith(b"[")):
        return None
    try:
        payload: Any = json.loads(frame_bytes.decode("utf-8"))
        items = payload.get("blocks", []) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return None
        return [TextBlock.model_validate(item) for item in items]
    except Exception:
        return None


class UniversalVisualAdapter(PlatformAdapter):
    """Default visual-first adapter that works across any WindowContext."""

    def __init__(
        self,
        capturer: ScreenCapturer | None = None,
        differ: FrameDiffer | None = None,
        ocr_engine: VisualOCREngine | None = None,
        use_frame_diff: bool = True,
    ) -> None:
        self.capturer = capturer or ScreenCapturer(force_headless=True)
        self.differ = differ or FrameDiffer()
        self.ocr_engine = ocr_engine or VisualOCREngine()
        self.use_frame_diff = use_frame_diff
        self._last_frames: dict[str, np.ndarray] = {}
        self.last_frame_hashes: dict[str, str] = {}

    @property
    def adapter_name(self) -> str:
        return "universal_visual"

    def supports_window(self, window: WindowContext) -> bool:
        """Universal visual fallback supports every window context."""
        return True

    def reset_window_state(self, window_id: str) -> None:
        """Clear cached frame state for a window."""
        self._last_frames.pop(window_id, None)
        self.last_frame_hashes.pop(window_id, None)

    def extract_blocks(
        self,
        window: WindowContext,
        frame_bytes: bytes | None = None,
        hint_blocks: list[TextBlock] | None = None,
    ) -> list[TextBlock]:
        """Capture or decode a frame, diff against prior frame, and extract TextBlocks."""
        if frame_bytes is not None:
            image = _decode_image_bytes(frame_bytes)
        else:
            image = self.capturer.capture_frame(window=window)

        curr_arr = to_rgb_array(image)

        if self.use_frame_diff:
            prev_arr = self._last_frames.get(window.window_id)
            regions, frame_hash = self.differ.diff(prev_arr, curr_arr)
            self._last_frames[window.window_id] = curr_arr
            self.last_frame_hashes[window.window_id] = frame_hash
            if not regions:
                return []
        else:
            frame_hash = self.differ.compute_hash(curr_arr)
            self.last_frame_hashes[window.window_id] = frame_hash
            regions = None

        return self.ocr_engine.extract_text_blocks(
            image, regions=regions, hint_blocks=hint_blocks
        )


class DOMAcceleratorAdapter(PlatformAdapter):
    """Optional accelerator adapter for browser/Electron DOM contexts."""

    def __init__(self, visual_fallback: UniversalVisualAdapter | None = None) -> None:
        self._fallback = visual_fallback or UniversalVisualAdapter()

    @property
    def adapter_name(self) -> str:
        return "web_dom"

    def supports_window(self, window: WindowContext) -> bool:
        return window.adapter_type == "dom"

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        structured = _parse_structured_blocks(frame_bytes)
        if structured is not None:
            return structured
        return self._fallback.extract_blocks(window, frame_bytes=frame_bytes)


class OSAccessibilityAdapter(PlatformAdapter):
    """Optional accelerator adapter for native OS Accessibility trees (UIA / AX)."""

    def __init__(self, visual_fallback: UniversalVisualAdapter | None = None) -> None:
        self._fallback = visual_fallback or UniversalVisualAdapter()

    @property
    def adapter_name(self) -> str:
        return "os_accessibility"

    def supports_window(self, window: WindowContext) -> bool:
        return window.adapter_type == "accessibility"

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        structured = _parse_structured_blocks(frame_bytes)
        if structured is not None:
            return structured
        return self._fallback.extract_blocks(window, frame_bytes=frame_bytes)
