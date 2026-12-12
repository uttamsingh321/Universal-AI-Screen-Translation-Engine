"""Shared contracts, schemas, and PlatformAdapter interface for Module 15."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal
from pydantic import BaseModel, Field


class BoundingBox(BaseModel):
    x: int
    y: int
    width: int
    height: int


class TextBlock(BaseModel):
    block_id: str
    text: str
    bbox: BoundingBox
    font_size: int = 14
    text_color: str = "#111111"
    bg_color: str = "#FFFFFF"
    confidence: float = 0.99
    direction: Literal["LTR", "RTL"] = "LTR"
    role: str = "generic"


class WindowContext(BaseModel):
    window_id: str
    app_name: str
    process_name: str
    title: str
    dpi_scale: float = 1.0
    adapter_type: Literal["visual", "dom", "accessibility", "mobile"] = "visual"


class FrameDeltaRequest(BaseModel):
    window: WindowContext
    target_lang: str
    source_lang: str = "en"
    blocks: list[TextBlock] = Field(default_factory=list)
    frame_hash: str = ""


class TranslatedBlock(BaseModel):
    block_id: str
    source_text: str
    translated_text: str
    bbox: BoundingBox
    font_size: int = 14
    text_color: str = "#111111"
    bg_color: str = "#FFFFFF"
    direction: Literal["LTR", "RTL"] = "LTR"
    source_tier: Literal["L1", "L2", "L3", "AI", "GLOSSARY"] = "AI"
    glossary_applied: bool = False
    pii_masked: bool = False
    latency_ms: float = 0.0


class FrameDeltaResponse(BaseModel):
    window_id: str
    target_lang: str
    blocks: list[TranslatedBlock] = Field(default_factory=list)
    total_latency_ms: float = 0.0
    cache_hits: int = 0
    ai_calls: int = 0


class GlossaryRule(BaseModel):
    id: str
    source_term: str
    target_lang: str
    target_term: str = ""
    rule_type: Literal["DNT", "FORCED"] = "DNT"
    domain: str = "general"
    active: bool = True


class TMEntry(BaseModel):
    id: str
    source_text: str
    normalized_text: str
    source_lang: str = "en"
    target_lang: str
    translated_text: str
    status: Literal["Auto-Translated", "Pending Review", "Approved", "Locked"] = "Auto-Translated"
    app_context: str = "global"
    hit_count: int = 0
    updated_at: str = ""


class AuditEvent(BaseModel):
    id: str
    timestamp: str
    actor: str
    role: str
    action: str
    resource_type: str
    resource_id: str
    details: str = ""


class UnifiedElementBounds(BaseModel):
    x: int
    y: int
    w: int
    h: int


class UnifiedElement(BaseModel):
    id: str
    text: str
    bounds: UnifiedElementBounds
    source: Literal["accessibility", "dom", "canvas", "ocr", "visual"] = "accessibility"
    bgColor: str = "#FFFFFF"
    textColor: str = "#1A1A1A"
    direction: Literal["LTR", "RTL"] = "LTR"
    fontSize: int = 14
    role: str = "generic"


class UnifiedElementsRequest(BaseModel):
    appId: str
    localeTarget: str
    sourceLocale: str = "en"
    elements: list[UnifiedElement] = Field(default_factory=list)


class UnifiedTranslatedElement(BaseModel):
    id: str
    sourceText: str
    translatedText: str
    bounds: UnifiedElementBounds
    source: Literal["accessibility", "dom", "canvas", "ocr", "visual"] = "accessibility"
    bgColor: str = "#FFFFFF"
    textColor: str = "#1A1A1A"
    direction: Literal["LTR", "RTL"] = "LTR"
    sourceTier: Literal["L1", "L2", "L3", "AI", "GLOSSARY"] = "AI"
    glossaryApplied: bool = False
    piiMasked: bool = False
    latencyMs: float = 0.0


class UnifiedElementsResponse(BaseModel):
    appId: str
    localeTarget: str
    normalizedLang: str
    elements: list[UnifiedTranslatedElement] = Field(default_factory=list)
    totalLatencyMs: float = 0.0
    cacheHits: int = 0
    aiCalls: int = 0


def normalize_locale(locale: str) -> str:
    """Normalize BCP-47 locale tags; preserve Chinese script/region variants (zh-CN, zh-TW)."""
    cleaned = (locale or "en").strip().replace("_", "-")
    if not cleaned:
        return "en"
    parts = cleaned.split("-")
    base = parts[0].lower()
    if base == "zh":
        region = parts[1].upper() if len(parts) > 1 else "CN"
        if region in ("TW", "HK", "MO", "HANT"):
            return "zh-TW"
        return "zh-CN"
    return base or "en"


class PlatformAdapter(ABC):
    """Pluggable adapter contract for Visual (default) and optional Accelerators."""

    @property
    @abstractmethod
    def adapter_name(self) -> str:
        """Unique identifier for the adapter."""

    @abstractmethod
    def supports_window(self, window: WindowContext) -> bool:
        """Return True if this adapter can handle the target window."""

    @abstractmethod
    def extract_blocks(
        self, window: WindowContext, frame_bytes: bytes | None = None
    ) -> list[TextBlock]:
        """Extract visible text blocks and layout metadata from the window/frame."""
