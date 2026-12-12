"""Visual Capture & OCR Agent (Module 15 - Universal Integration Framework)."""

from visual_agent.capture import ScreenCapturer
from visual_agent.frame_diff import FrameDiffer
from visual_agent.mobile_adapter import MobileAdapter
from visual_agent.ocr_engine import VisualOCREngine
from visual_agent.visual_adapter import (
    DOMAcceleratorAdapter,
    OSAccessibilityAdapter,
    UniversalVisualAdapter,
)

__all__ = [
    "FrameDiffer",
    "VisualOCREngine",
    "ScreenCapturer",
    "UniversalVisualAdapter",
    "DOMAcceleratorAdapter",
    "OSAccessibilityAdapter",
    "MobileAdapter",
]
