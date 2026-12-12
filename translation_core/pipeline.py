"""End-to-end Translation Pipeline: PII -> Glossary -> TM (L1/L2/L3) -> AI -> Restore -> Store."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from shared_contracts import (
    FrameDeltaRequest,
    FrameDeltaResponse,
    TextBlock,
    TranslatedBlock,
)

from .ai_orchestrator import AIOrchestrator
from .glossary import GlossaryEnforcer
from .local_dict import LocalDictionaryLookup
from .pii_redactor import PIIRedactor
from .tm_store import CentralTMStore

_GLOSS_ONLY_RE = re.compile(r"^(?:\s*\{\{GLOSS_\d+\}\}\s*)+$")


class TranslationPipeline:
    """Orchestrates PII redaction, glossary enforcement, 3-tier TM, and AI translation."""

    def __init__(
        self,
        pii_redactor: PIIRedactor | None = None,
        glossary: GlossaryEnforcer | None = None,
        tm_store: CentralTMStore | None = None,
        ai_orchestrator: AIOrchestrator | None = None,
        local_dict: LocalDictionaryLookup | None = None,
        db_path: str = "data/module15.db",
    ) -> None:
        self.pii_redactor = pii_redactor or PIIRedactor()
        self.glossary = glossary or GlossaryEnforcer(db_path=db_path)
        self.tm_store = tm_store or CentralTMStore(db_path=db_path)
        self.ai_orchestrator = ai_orchestrator or AIOrchestrator()
        self.local_dict = local_dict or LocalDictionaryLookup()

    def translate_block(
        self,
        block: TextBlock,
        target_lang: str,
        source_lang: str = "en",
        app_context: str = "global",
    ) -> TranslatedBlock:
        """Translate a single ``TextBlock`` through the full privacy-preserving pipeline."""
        start = time.perf_counter()
        direction = self.ai_orchestrator.get_direction(target_lang)

        if not block.text or not block.text.strip():
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return TranslatedBlock(
                block_id=block.block_id,
                source_text=block.text,
                translated_text=block.text,
                bbox=block.bbox,
                font_size=block.font_size,
                text_color=block.text_color,
                bg_color=block.bg_color,
                direction=direction,
                source_tier="L1",
                glossary_applied=False,
                pii_masked=False,
                latency_ms=round(elapsed_ms, 3),
            )

        # 1. PII Redaction
        pii_masked_text, pii_map, had_pii = self.pii_redactor.mask(block.text)

        # 2. Pre-translation Glossary enforcement
        gloss_masked_text, gloss_map, applied_rule_ids = self.glossary.apply_pre_translation(
            pii_masked_text, target_lang
        )
        glossary_applied = len(applied_rule_ids) > 0

        # 3. L1 / L2 / L3 TM Lookup (scope by UI element role when non-generic)
        element_role = getattr(block, "role", "generic") or "generic"
        lookup_ctx = f"global:{element_role}" if element_role != "generic" else app_context
        store_ctx = f"global:{element_role}" if element_role != "generic" else "global"

        tm_entry, tm_tier = self.tm_store.lookup(
            gloss_masked_text, target_lang=target_lang, app_context=lookup_ctx
        )

        if tm_entry is not None and tm_tier is not None:
            core_translated = tm_entry.translated_text
            source_tier = tm_tier
        elif glossary_applied and _GLOSS_ONLY_RE.fullmatch(gloss_masked_text):
            # Entire block is covered by glossary rules; no AI call needed.
            core_translated = gloss_masked_text
            source_tier = "GLOSSARY"
        else:
            # 4a. Local Dictionary / NMT fallback (when generic UI role)
            dict_hit = (
                self.local_dict.lookup(gloss_masked_text, target_lang)
                if element_role == "generic"
                else None
            )
            if dict_hit is not None:
                core_translated = dict_hit
                source_tier = "AI"
            else:
                # 4b. AI Orchestrator fallback for OOV / role-aware / non-dictionary terms
                ai_result = self.ai_orchestrator.translate(
                    gloss_masked_text,
                    target_lang=target_lang,
                    source_lang=source_lang,
                    element_role=element_role,
                )
                core_translated = ai_result.translated_text
                source_tier = "AI"

            # Store masked/template translation in Central TM under "global" (or role-scoped) for cross-app reuse.
            self.tm_store.store(
                source_text=gloss_masked_text,
                target_lang=target_lang,
                translated_text=core_translated,
                source_lang=source_lang,
                status="Auto-Translated",
                app_context=store_ctx,
                from_ai=True,
            )

        # 5. Post-translation Glossary restoration
        post_gloss_text = self.glossary.apply_post_translation(core_translated, gloss_map)

        # 6. Unmask PII
        final_text = self.pii_redactor.unmask(post_gloss_text, pii_map)

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return TranslatedBlock(
            block_id=block.block_id,
            source_text=block.text,
            translated_text=final_text,
            bbox=block.bbox,
            font_size=block.font_size,
            text_color=block.text_color,
            bg_color=block.bg_color,
            direction=direction,
            source_tier=source_tier,
            glossary_applied=glossary_applied,
            pii_masked=had_pii,
            latency_ms=round(elapsed_ms, 3),
        )

    def translate_frame(self, request: FrameDeltaRequest) -> FrameDeltaResponse:
        """Translate all blocks in a ``FrameDeltaRequest``."""
        start = time.perf_counter()
        app_context = request.window.app_name or "global"
        translated_blocks: list[TranslatedBlock] = []
        cache_hits = 0
        ai_calls = 0

        for block in request.blocks:
            tb = self.translate_block(
                block=block,
                target_lang=request.target_lang,
                source_lang=request.source_lang,
                app_context=app_context,
            )
            translated_blocks.append(tb)
            if tb.source_tier in ("L1", "L2", "L3"):
                cache_hits += 1
            elif tb.source_tier == "AI":
                ai_calls += 1

        total_ms = (time.perf_counter() - start) * 1000.0
        return FrameDeltaResponse(
            window_id=request.window.window_id,
            target_lang=request.target_lang,
            blocks=translated_blocks,
            total_latency_ms=round(total_ms, 3),
            cache_hits=cache_hits,
            ai_calls=ai_calls,
        )
