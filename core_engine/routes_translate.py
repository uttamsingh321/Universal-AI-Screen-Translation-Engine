"""Translation Blueprint (/api/v1/translate/*)."""

from __future__ import annotations

import base64
import io
from typing import Any

from flask import Blueprint, jsonify, request
from pydantic import ValidationError

from core_engine.adapters import AdapterRegistry
from core_engine.audit import ObservabilityStore
from core_engine.runtime_helpers import (
    ELEMENT_SOURCE_TO_ADAPTER_TYPE,
    decode_base64_image,
    run_pipeline,
)
from shared_contracts import (
    BoundingBox,
    FrameDeltaRequest,
    TextBlock,
    UnifiedElementBounds,
    UnifiedElementsRequest,
    UnifiedElementsResponse,
    UnifiedTranslatedElement,
    WindowContext,
    normalize_locale,
)


def create_translate_blueprint(
    obs_store: ObservabilityStore,
    registry: AdapterRegistry,
    pipeline: Any,
    overlay_renderer: Any,
) -> Blueprint:
    bp = Blueprint("translate", __name__)

    @bp.post("/api/v1/translate/delta")
    def translate_delta() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON body is required"}), 400
        try:
            req = FrameDeltaRequest.model_validate(payload)
        except ValidationError as exc:
            return jsonify({"error": "Invalid FrameDeltaRequest", "details": exc.errors()}), 400

        try:
            resp = run_pipeline(pipeline, req)
        except Exception as exc:
            obs_store.log_error("ERROR", "translate_delta", str(exc))
            return jsonify({"error": "Translation pipeline failed", "details": str(exc)}), 500

        tier_counts: dict[str, int] = {}
        for blk in resp.blocks:
            tier_counts[blk.source_tier] = tier_counts.get(blk.source_tier, 0) + 1

        obs_store.record_metric(
            window_id=req.window.window_id,
            target_lang=req.target_lang,
            block_count=len(resp.blocks),
            cache_hits=resp.cache_hits,
            ai_calls=resp.ai_calls,
            total_latency_ms=resp.total_latency_ms,
            app_name=req.window.app_name,
            source_tiers=tier_counts,
        )
        return jsonify(resp.model_dump())

    @bp.post("/api/v1/translate/frame")
    def translate_frame() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON body is required"}), 400

        try:
            window = WindowContext.model_validate(payload.get("window", {}))
        except ValidationError as exc:
            return jsonify({"error": "Invalid window context", "details": exc.errors()}), 400

        target_lang = str(payload.get("target_lang", "")).strip()
        if not target_lang:
            return jsonify({"error": "target_lang is required"}), 400

        image_b64 = payload.get("image_base64", "")
        if not isinstance(image_b64, str) or not image_b64.strip():
            return jsonify({"error": "image_base64 is required"}), 400

        try:
            frame_bytes = decode_base64_image(image_b64)
        except Exception as exc:
            return jsonify({"error": "Invalid base64 image", "details": str(exc)}), 400

        try:
            adapter = registry.select_adapter(window)
            blocks = adapter.extract_blocks(window, frame_bytes)
            delta_req = FrameDeltaRequest(
                window=window,
                target_lang=target_lang,
                source_lang=str(payload.get("source_lang", "en")),
                blocks=blocks,
                frame_hash=str(payload.get("frame_hash", "")),
            )
            resp = run_pipeline(pipeline, delta_req)

            rendered_bytes = frame_bytes
            if overlay_renderer is not None and hasattr(overlay_renderer, "render"):
                from PIL import Image

                pil_img = Image.open(io.BytesIO(frame_bytes))
                rendered_img = overlay_renderer.render(
                    pil_img, resp.blocks, dpi_scale=window.dpi_scale
                )
                out_buf = io.BytesIO()
                rendered_img.save(out_buf, format="PNG", compress_level=1)
                rendered_bytes = out_buf.getvalue()

            overlay_b64 = base64.b64encode(rendered_bytes).decode("ascii")
        except Exception as exc:
            obs_store.log_error("ERROR", "translate_frame", str(exc))
            return jsonify({"error": "Frame translation failed", "details": str(exc)}), 500

        tier_counts: dict[str, int] = {}
        for blk in resp.blocks:
            tier_counts[blk.source_tier] = tier_counts.get(blk.source_tier, 0) + 1

        obs_store.record_metric(
            window_id=window.window_id,
            target_lang=target_lang,
            block_count=len(resp.blocks),
            cache_hits=resp.cache_hits,
            ai_calls=resp.ai_calls,
            total_latency_ms=resp.total_latency_ms,
            app_name=window.app_name,
            source_tiers=tier_counts,
        )

        result = resp.model_dump()
        result["adapter_used"] = adapter.adapter_name
        result["overlay_image_base64"] = overlay_b64
        return jsonify(result)

    @bp.post("/api/v1/translate/elements")
    def translate_elements() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON body is required"}), 400
        try:
            req = UnifiedElementsRequest.model_validate(payload)
        except ValidationError as exc:
            return jsonify({"error": "Invalid UnifiedElementsRequest", "details": exc.errors()}), 400

        normalized_lang = normalize_locale(req.localeTarget)
        normalized_source_lang = normalize_locale(req.sourceLocale)
        first_source = req.elements[0].source if req.elements else "visual"
        adapter_type = ELEMENT_SOURCE_TO_ADAPTER_TYPE.get(first_source, "visual")

        window = WindowContext(
            window_id=req.appId,
            app_name=req.appId,
            process_name=req.appId,
            title=req.appId,
            adapter_type=adapter_type,
        )
        blocks = [
            TextBlock(
                block_id=el.id,
                text=el.text,
                bbox=BoundingBox(
                    x=el.bounds.x,
                    y=el.bounds.y,
                    width=el.bounds.w,
                    height=el.bounds.h,
                ),
                font_size=el.fontSize,
                text_color=el.textColor,
                bg_color=el.bgColor,
                direction=el.direction,
                role=el.role,
            )
            for el in req.elements
        ]
        delta_req = FrameDeltaRequest(
            window=window,
            target_lang=normalized_lang,
            source_lang=normalized_source_lang,
            blocks=blocks,
        )

        try:
            resp = run_pipeline(pipeline, delta_req)
        except Exception as exc:
            obs_store.log_error("ERROR", "translate_elements", str(exc))
            return jsonify({"error": "Translation pipeline failed", "details": str(exc)}), 500

        tier_counts: dict[str, int] = {}
        for blk in resp.blocks:
            tier_counts[blk.source_tier] = tier_counts.get(blk.source_tier, 0) + 1

        obs_store.record_metric(
            window_id=req.appId,
            target_lang=normalized_lang,
            block_count=len(resp.blocks),
            cache_hits=resp.cache_hits,
            ai_calls=resp.ai_calls,
            total_latency_ms=resp.total_latency_ms,
            app_name=req.appId,
            source_tiers=tier_counts,
        )

        translated_elements = [
            UnifiedTranslatedElement(
                id=blk.block_id,
                sourceText=blk.source_text,
                translatedText=blk.translated_text,
                bounds=UnifiedElementBounds(
                    x=blk.bbox.x,
                    y=blk.bbox.y,
                    w=blk.bbox.width,
                    h=blk.bbox.height,
                ),
                source=req.elements[idx].source if idx < len(req.elements) else "visual",
                bgColor=blk.bg_color,
                textColor=blk.text_color,
                direction=blk.direction,
                sourceTier=blk.source_tier,
                glossaryApplied=blk.glossary_applied,
                piiMasked=blk.pii_masked,
                latencyMs=blk.latency_ms,
            )
            for idx, blk in enumerate(resp.blocks)
        ]

        unified_resp = UnifiedElementsResponse(
            appId=req.appId,
            localeTarget=req.localeTarget,
            normalizedLang=normalized_lang,
            elements=translated_elements,
            totalLatencyMs=resp.total_latency_ms,
            cacheHits=resp.cache_hits,
            aiCalls=resp.ai_calls,
        )
        return jsonify(unified_resp.model_dump())

    return bp
