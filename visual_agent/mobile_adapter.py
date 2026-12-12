"""Mobile PlatformAdapter for Android AccessibilityService + MediaProjection fallback."""

from __future__ import annotations

import base64
import json
from typing import Any

from shared_contracts import BoundingBox, PlatformAdapter, TextBlock, WindowContext
from visual_agent.frame_diff import FrameDiffer
from visual_agent.ocr_engine import VisualOCREngine
from visual_agent.visual_adapter import UniversalVisualAdapter


def _extract_bbox(raw_bounds: Any) -> BoundingBox | None:
    """Convert Android node bounds dict into a BoundingBox, or None if invalid/empty."""
    if not isinstance(raw_bounds, dict):
        return None
    x = int(raw_bounds.get("x", raw_bounds.get("left", 0)))
    y = int(raw_bounds.get("y", raw_bounds.get("top", 0)))
    if "w" in raw_bounds or "width" in raw_bounds:
        width = int(raw_bounds.get("w", raw_bounds.get("width", 0)))
    elif "right" in raw_bounds:
        width = int(raw_bounds["right"]) - x
    else:
        width = 0

    if "h" in raw_bounds or "height" in raw_bounds:
        height = int(raw_bounds.get("h", raw_bounds.get("height", 0)))
    elif "bottom" in raw_bounds:
        height = int(raw_bounds["bottom"]) - y
    else:
        height = 0

    if width <= 0 or height <= 0:
        return None
    return BoundingBox(x=x, y=y, width=width, height=height)


def _iter_nodes(nodes: list[Any]) -> list[dict[str, Any]]:
    """Flatten AccessibilityNodeInfo nodes, including any nested children."""
    flat: list[dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        flat.append(node)
        children = node.get("children")
        if isinstance(children, list) and children:
            flat.extend(_iter_nodes(children))
    return flat


def _parse_accessibility_nodes(
    frame_bytes: bytes | None,
) -> tuple[list[TextBlock] | None, bytes | None]:
    """Parse Layer A AccessibilityNodeInfo JSON and optional Layer B fallback image.

    Returns:
        (blocks, fallback_image_bytes):
        - blocks is a list of TextBlocks if JSON was valid (may be empty if no usable text).
        - blocks is None if frame_bytes is not JSON (e.g. raw PNG/JPEG MediaProjection frame).
    """
    if not frame_bytes:
        return None, None
    stripped = frame_bytes.lstrip()
    if not (stripped.startswith(b"{") or stripped.startswith(b"[")):
        return None, frame_bytes

    try:
        payload: Any = json.loads(frame_bytes.decode("utf-8"))
    except Exception:
        return None, frame_bytes

    fallback_image: bytes | None = None
    if isinstance(payload, dict):
        raw_nodes = payload.get("nodes", [])
        b64_img = payload.get("image_base64") or payload.get("screenshot")
        if isinstance(b64_img, str) and b64_img.strip():
            try:
                fallback_image = base64.b64decode(b64_img)
            except Exception:
                fallback_image = None
    elif isinstance(payload, list):
        raw_nodes = payload
    else:
        return None, None

    if not isinstance(raw_nodes, list):
        return [], fallback_image

    blocks: list[TextBlock] = []
    for idx, node in enumerate(_iter_nodes(raw_nodes)):
        raw_text = node.get("text")
        if raw_text is None:
            continue
        text = str(raw_text).strip()
        if not text:
            continue

        bbox = _extract_bbox(node.get("bounds") or node.get("bbox"))
        if bbox is None:
            continue

        block_id = str(node.get("id") or f"mobile_node_{idx}")
        direction = node.get("direction", "LTR")
        if direction not in ("LTR", "RTL"):
            direction = "LTR"

        blocks.append(
            TextBlock(
                block_id=block_id,
                text=text,
                bbox=bbox,
                font_size=int(node.get("fontSize", node.get("font_size", 14))),
                text_color=str(node.get("textColor", node.get("text_color", "#111111"))),
                bg_color=str(node.get("bgColor", node.get("bg_color", "#FFFFFF"))),
                confidence=float(node.get("confidence", 0.99)),
                direction=direction,
            )
        )

    return blocks, fallback_image


class MobileAdapter(PlatformAdapter):
    """Python-side adapter for Android AccessibilityService (Layer A) + MediaProjection OCR (Layer B)."""

    def __init__(
        self,
        visual_fallback: UniversalVisualAdapter | None = None,
        differ: FrameDiffer | None = None,
        ocr_engine: VisualOCREngine | None = None,
        use_frame_diff: bool = True,
    ) -> None:
        self._fallback = visual_fallback or UniversalVisualAdapter(
            differ=differ,
            ocr_engine=ocr_engine,
            use_frame_diff=use_frame_diff,
        )

    @property
    def adapter_name(self) -> str:
        return "mobile"

    def supports_window(self, window: WindowContext) -> bool:
        return window.adapter_type == "mobile"

    def reset_window_state(self, window_id: str) -> None:
        """Clear cached frame-diff state for a mobile window."""
        self._fallback.reset_window_state(window_id)

    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        """Extract TextBlocks via Layer A AccessibilityNodeInfo or Layer B MediaProjection OCR."""
        blocks, fallback_image = _parse_accessibility_nodes(frame_bytes)
        if blocks:
            return blocks
        return self._fallback.extract_blocks(window, frame_bytes=fallback_image)
