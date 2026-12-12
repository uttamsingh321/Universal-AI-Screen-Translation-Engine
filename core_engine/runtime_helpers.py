"""Runtime helpers, fallback stores, and pipeline/overlay loaders for Module 15."""

from __future__ import annotations

import base64
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from shared_contracts import (
    FrameDeltaRequest,
    FrameDeltaResponse,
    GlossaryRule,
    TMEntry,
    TranslatedBlock,
)

WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ADMIN_PORTAL_DIR = os.path.join(WORKSPACE_ROOT, "admin_portal")
DEFAULT_WEB_READER_DIR = os.path.join(WORKSPACE_ROOT, "web_reader")

ELEMENT_SOURCE_TO_ADAPTER_TYPE = {
    "accessibility": "accessibility",
    "dom": "dom",
    "canvas": "visual",
    "ocr": "visual",
    "visual": "visual",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FallbackGlossaryTMStore:
    """SQLite-backed fallback Glossary & TM store used only if translation_core fails to import."""

    def __init__(self, db_path: str = "data/module15.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS glossary_rules (
                    id TEXT PRIMARY KEY,
                    source_term TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    target_term TEXT NOT NULL DEFAULT '',
                    rule_type TEXT NOT NULL,
                    domain TEXT NOT NULL DEFAULT 'general',
                    active INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tm_entries (
                    id TEXT PRIMARY KEY,
                    source_text TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    source_lang TEXT NOT NULL DEFAULT 'en',
                    target_lang TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Auto-Translated',
                    app_context TEXT NOT NULL DEFAULT 'global',
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def list_glossary(self) -> list[GlossaryRule]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM glossary_rules ORDER BY source_term ASC").fetchall()
        return [
            GlossaryRule(
                id=r["id"],
                source_term=r["source_term"],
                target_lang=r["target_lang"],
                target_term=r["target_term"],
                rule_type=r["rule_type"],
                domain=r["domain"],
                active=bool(r["active"]),
            )
            for r in rows
        ]

    def upsert_glossary(self, rule: GlossaryRule) -> GlossaryRule:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO glossary_rules (id, source_term, target_lang, target_term, rule_type, domain, active)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_term = excluded.source_term,
                    target_lang = excluded.target_lang,
                    target_term = excluded.target_term,
                    rule_type = excluded.rule_type,
                    domain = excluded.domain,
                    active = excluded.active
                """,
                (
                    rule.id,
                    rule.source_term,
                    rule.target_lang,
                    rule.target_term,
                    rule.rule_type,
                    rule.domain,
                    1 if rule.active else 0,
                ),
            )
        return rule

    def delete_glossary(self, rule_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM glossary_rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def list_tm(
        self,
        status: str | None = None,
        target_lang: str | None = None,
        query: str | None = None,
    ) -> list[TMEntry]:
        sql = "SELECT * FROM tm_entries WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if target_lang:
            sql += " AND target_lang = ?"
            params.append(target_lang)
        if query:
            sql += " AND (source_text LIKE ? OR translated_text LIKE ?)"
            like = f"%{query}%"
            params.extend([like, like])
        sql += " ORDER BY updated_at DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            TMEntry(
                id=r["id"],
                source_text=r["source_text"],
                normalized_text=r["normalized_text"],
                source_lang=r["source_lang"],
                target_lang=r["target_lang"],
                translated_text=r["translated_text"],
                status=r["status"],
                app_context=r["app_context"],
                hit_count=r["hit_count"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def update_tm_status(self, entry_id: str, new_status: str) -> TMEntry | None:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE tm_entries SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, now, entry_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM tm_entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return None
        return TMEntry(
            id=row["id"],
            source_text=row["source_text"],
            normalized_text=row["normalized_text"],
            source_lang=row["source_lang"],
            target_lang=row["target_lang"],
            translated_text=row["translated_text"],
            status=row["status"],
            app_context=row["app_context"],
            hit_count=row["hit_count"],
            updated_at=row["updated_at"],
        )

    def import_tm(self, entries: list[TMEntry]) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            for entry in entries:
                entry_id = entry.id or str(uuid.uuid4())
                norm = entry.normalized_text or entry.source_text.strip().lower()
                conn.execute(
                    """
                    INSERT INTO tm_entries (
                        id, source_text, normalized_text, source_lang, target_lang,
                        translated_text, status, app_context, hit_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        source_text = excluded.source_text,
                        normalized_text = excluded.normalized_text,
                        target_lang = excluded.target_lang,
                        translated_text = excluded.translated_text,
                        status = excluded.status,
                        app_context = excluded.app_context,
                        updated_at = excluded.updated_at
                    """,
                    (
                        entry_id,
                        entry.source_text,
                        norm,
                        entry.source_lang,
                        entry.target_lang,
                        entry.translated_text,
                        entry.status,
                        entry.app_context,
                        entry.hit_count,
                        entry.updated_at or now,
                    ),
                )
        return len(entries)


class FallbackTranslationPipeline:
    """Minimal fallback pipeline if translation_core is not importable."""

    def __init__(self, store: FallbackGlossaryTMStore) -> None:
        self.store = store

    def translate_delta(self, req: FrameDeltaRequest) -> FrameDeltaResponse:
        t0 = time.perf_counter()
        out: list[TranslatedBlock] = []
        for blk in req.blocks:
            out.append(
                TranslatedBlock(
                    block_id=blk.block_id,
                    source_text=blk.text,
                    translated_text=f"[{req.target_lang}] {blk.text}",
                    bbox=blk.bbox,
                    font_size=blk.font_size,
                    text_color=blk.text_color,
                    bg_color=blk.bg_color,
                    direction="RTL" if req.target_lang.startswith("ar") else blk.direction,
                    source_tier="AI",
                    latency_ms=0.1,
                )
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return FrameDeltaResponse(
            window_id=req.window.window_id,
            target_lang=req.target_lang,
            blocks=out,
            total_latency_ms=round(elapsed_ms, 3),
            cache_hits=0,
            ai_calls=len(out),
        )


def load_translation_pipeline(db_path: str) -> tuple[Any, FallbackGlossaryTMStore | None]:
    """Attempt to load translation_core.TranslationPipeline, falling back gracefully."""
    try:
        from translation_core.pipeline import TranslationPipeline  # type: ignore

        return TranslationPipeline(db_path=db_path), None
    except Exception:
        try:
            from translation_core import TranslationPipeline  # type: ignore

            return TranslationPipeline(db_path=db_path), None
        except Exception:
            fallback_store = FallbackGlossaryTMStore(db_path=db_path)
            return FallbackTranslationPipeline(fallback_store), fallback_store


def load_overlay_renderer() -> Any:
    """Attempt to load overlay_engine.OverlayRenderer, falling back to None."""
    try:
        from overlay_engine.renderer import OverlayRenderer  # type: ignore

        return OverlayRenderer()
    except Exception:
        try:
            from overlay_engine import OverlayRenderer  # type: ignore

            return OverlayRenderer()
        except Exception:
            return None


def run_pipeline(pipeline: Any, req: FrameDeltaRequest) -> FrameDeltaResponse:
    if hasattr(pipeline, "translate_frame"):
        res = pipeline.translate_frame(req)
    elif hasattr(pipeline, "translate_delta"):
        res = pipeline.translate_delta(req)
    elif hasattr(pipeline, "process_delta"):
        res = pipeline.process_delta(req)
    elif hasattr(pipeline, "run"):
        res = pipeline.run(req)
    else:
        raise RuntimeError("TranslationPipeline has no translate_frame/translate_delta/process_delta/run method")
    if isinstance(res, FrameDeltaResponse):
        return res
    return FrameDeltaResponse.model_validate(res)


def decode_base64_image(data: str) -> bytes:
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    return base64.b64decode(data)
