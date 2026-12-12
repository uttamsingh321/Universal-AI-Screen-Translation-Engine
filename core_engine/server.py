"""Flask REST API & integration server for Module 15 Core Engine."""

from __future__ import annotations

import base64
import csv
import io
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from flask import Flask, Response, jsonify, request, send_from_directory
from flask_cors import CORS
from pydantic import ValidationError

from core_engine.adapters import AdapterRegistry, create_default_registry
from core_engine.audit import AuditLogger, ObservabilityStore
from core_engine.auth import RBACManager, VALID_ROLES
from shared_contracts import (
    BoundingBox,
    FrameDeltaRequest,
    FrameDeltaResponse,
    GlossaryRule,
    TMEntry,
    TextBlock,
    TranslatedBlock,
    UnifiedElementBounds,
    UnifiedElementsRequest,
    UnifiedElementsResponse,
    UnifiedTranslatedElement,
    WindowContext,
    normalize_locale,
)

WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ADMIN_PORTAL_DIR = os.path.join(WORKSPACE_ROOT, "admin_portal")
DEFAULT_WEB_READER_DIR = os.path.join(WORKSPACE_ROOT, "web_reader")

_ELEMENT_SOURCE_TO_ADAPTER_TYPE = {
    "accessibility": "accessibility",
    "dom": "dom",
    "canvas": "visual",
    "ocr": "visual",
    "visual": "visual",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class _FallbackGlossaryTMStore:
    """SQLite-backed fallback for Glossary and TM when translation_core is unavailable."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._mem_conn: sqlite3.Connection | None = None
        if db_path == ":memory:":
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._mem_conn.row_factory = sqlite3.Row
        self._init_tables()

    def _connect(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _close(self, conn: sqlite3.Connection) -> None:
        if self._mem_conn is None:
            conn.close()

    def _init_tables(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS glossary_rules (
                    id TEXT PRIMARY KEY,
                    source_term TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    target_term TEXT NOT NULL DEFAULT '',
                    rule_type TEXT NOT NULL DEFAULT 'DNT',
                    domain TEXT NOT NULL DEFAULT 'general',
                    active INTEGER NOT NULL DEFAULT 1
                );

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
                );
                """
            )
            conn.commit()
        finally:
            self._close(conn)

    def list_glossary(self) -> list[GlossaryRule]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, source_term, target_lang, target_term, rule_type, domain, active FROM glossary_rules"
            ).fetchall()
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
        finally:
            self._close(conn)

    def upsert_glossary(self, rule: GlossaryRule) -> GlossaryRule:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO glossary_rules
                    (id, source_term, target_lang, target_term, rule_type, domain, active)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule.id,
                    rule.source_term,
                    rule.target_lang,
                    rule.target_term,
                    rule.rule_type,
                    rule.domain,
                    int(rule.active),
                ),
            )
            conn.commit()
            return rule
        finally:
            self._close(conn)

    def delete_glossary(self, rule_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM glossary_rules WHERE id = ?", (rule_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            self._close(conn)

    def list_tm(
        self,
        status: str | None = None,
        target_lang: str | None = None,
        query: str | None = None,
    ) -> list[TMEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if target_lang:
            clauses.append("target_lang = ?")
            params.append(target_lang)
        if query:
            clauses.append("(source_text LIKE ? OR translated_text LIKE ?)")
            params.extend([f"%{query}%", f"%{query}%"])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT id, source_text, normalized_text, source_lang, target_lang,
                       translated_text, status, app_context, hit_count, updated_at
                FROM tm_entries
                {where_sql}
                ORDER BY updated_at DESC
                """,
                params,
            ).fetchall()
            return [TMEntry(**dict(r)) for r in rows]
        finally:
            self._close(conn)

    def update_tm_status(self, entry_id: str, status: str) -> TMEntry | None:
        conn = self._connect()
        try:
            now = _utc_now_iso()
            cur = conn.execute(
                "UPDATE tm_entries SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, entry_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                """
                SELECT id, source_text, normalized_text, source_lang, target_lang,
                       translated_text, status, app_context, hit_count, updated_at
                FROM tm_entries WHERE id = ?
                """,
                (entry_id,),
            ).fetchone()
            return TMEntry(**dict(row)) if row else None
        finally:
            self._close(conn)

    def import_tm(self, entries: list[TMEntry]) -> int:
        conn = self._connect()
        try:
            now = _utc_now_iso()
            count = 0
            for entry in entries:
                entry_id = entry.id or str(uuid.uuid4())
                norm = entry.normalized_text or entry.source_text.strip().lower()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO tm_entries
                        (id, source_text, normalized_text, source_lang, target_lang,
                         translated_text, status, app_context, hit_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                count += 1
            conn.commit()
            return count
        finally:
            self._close(conn)


class _FallbackTranslationPipeline:
    """Graceful fallback pipeline when translation_core is not yet available."""

    def __init__(self, store: _FallbackGlossaryTMStore) -> None:
        self.store = store

    def translate_delta(self, req: FrameDeltaRequest) -> FrameDeltaResponse:
        start = time.perf_counter()
        translated_blocks: list[TranslatedBlock] = []
        for block in req.blocks:
            t_start = time.perf_counter()
            translated_text = f"[{req.target_lang}] {block.text}" if block.text else ""
            translated_blocks.append(
                TranslatedBlock(
                    block_id=block.block_id,
                    source_text=block.text,
                    translated_text=translated_text,
                    bbox=block.bbox,
                    font_size=block.font_size,
                    text_color=block.text_color,
                    bg_color=block.bg_color,
                    direction=block.direction,
                    source_tier="AI",
                    glossary_applied=False,
                    pii_masked=False,
                    latency_ms=round((time.perf_counter() - t_start) * 1000, 3),
                )
            )
        total_ms = round((time.perf_counter() - start) * 1000, 3)
        return FrameDeltaResponse(
            window_id=req.window.window_id,
            target_lang=req.target_lang,
            blocks=translated_blocks,
            total_latency_ms=total_ms,
            cache_hits=0,
            ai_calls=len(translated_blocks),
        )


def _load_translation_pipeline(db_path: str) -> tuple[Any, _FallbackGlossaryTMStore | None]:
    """Attempt to load translation_core.TranslationPipeline, falling back gracefully."""
    try:
        from translation_core.pipeline import TranslationPipeline  # type: ignore

        return TranslationPipeline(db_path=db_path), None
    except Exception:
        try:
            from translation_core import TranslationPipeline  # type: ignore

            return TranslationPipeline(db_path=db_path), None
        except Exception:
            fallback_store = _FallbackGlossaryTMStore(db_path=db_path)
            return _FallbackTranslationPipeline(fallback_store), fallback_store


def _load_overlay_renderer() -> Any:
    """Attempt to load overlay_engine.OverlayRenderer, falling back to pass-through."""
    try:
        from overlay_engine.renderer import OverlayRenderer  # type: ignore

        return OverlayRenderer()
    except Exception:
        try:
            from overlay_engine import OverlayRenderer  # type: ignore

            return OverlayRenderer()
        except Exception:
            return None


def _run_pipeline(pipeline: Any, req: FrameDeltaRequest) -> FrameDeltaResponse:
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


def _decode_base64_image(data: str) -> bytes:
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    return base64.b64decode(data)


def create_app(
    db_path: str = "data/module15.db",
    jwt_secret: str | None = None,
    admin_portal_dir: str | None = None,
    adapter_registry: AdapterRegistry | None = None,
    web_reader_dir: str | None = None,
) -> Flask:
    """Create and configure the Module 15 Flask application."""
    app = Flask(__name__)
    CORS(app)

    portal_dir = admin_portal_dir or DEFAULT_ADMIN_PORTAL_DIR
    reader_dir = web_reader_dir or DEFAULT_WEB_READER_DIR
    rbac = RBACManager(secret=jwt_secret)
    audit_logger = AuditLogger(db_path=db_path)
    obs_store = ObservabilityStore(db_path=db_path)
    registry = adapter_registry or create_default_registry()
    pipeline, fallback_store = _load_translation_pipeline(db_path=db_path)
    overlay_renderer = _load_overlay_renderer()

    app.extensions["rbac"] = rbac
    app.extensions["audit_logger"] = audit_logger
    app.extensions["obs_store"] = obs_store
    app.extensions["adapter_registry"] = registry
    app.extensions["pipeline"] = pipeline

    # --- Health & Auth ---

    @app.get("/health")
    def health() -> Any:
        return jsonify(
            {
                "status": "ok",
                "service": "module15-core-engine",
                "adapters": registry.list_adapters(),
                "db_path": db_path,
            }
        )

    @app.post("/api/v1/auth/login")
    def login() -> Any:
        payload = request.get_json(silent=True) or {}
        username = str(payload.get("username", "")).strip()
        role = str(payload.get("role", "Admin")).strip()

        if not username:
            return jsonify({"error": "username is required"}), 400
        if role not in VALID_ROLES:
            return jsonify({"error": f"Invalid role. Must be one of {list(VALID_ROLES)}"}), 400

        token = rbac.issue_token(username=username, role=role)
        audit_logger.record(
            actor=username,
            role=role,
            action="AUTH_LOGIN",
            resource_type="session",
            resource_id=username,
            details="Issued JWT via dev/demo login",
        )
        return jsonify(
            {
                "token": token,
                "username": username,
                "role": role,
                "expires_in": rbac.token_ttl_seconds,
            }
        )

    # --- Translation Endpoints ---

    @app.post("/api/v1/translate/delta")
    def translate_delta() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON body is required"}), 400
        try:
            req = FrameDeltaRequest.model_validate(payload)
        except ValidationError as exc:
            return jsonify({"error": "Invalid FrameDeltaRequest", "details": exc.errors()}), 400

        try:
            resp = _run_pipeline(pipeline, req)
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

    @app.post("/api/v1/translate/frame")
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
            frame_bytes = _decode_base64_image(image_b64)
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
            resp = _run_pipeline(pipeline, delta_req)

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

    @app.post("/api/v1/translate/elements")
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
        adapter_type = _ELEMENT_SOURCE_TO_ADAPTER_TYPE.get(first_source, "visual")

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
            resp = _run_pipeline(pipeline, delta_req)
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

    # --- Glossary Endpoints ---

    @app.get("/api/v1/glossary")
    def get_glossary() -> Any:
        glossary_mgr = getattr(pipeline, "glossary", None)
        if glossary_mgr is not None and hasattr(glossary_mgr, "list_rules"):
            rules = glossary_mgr.list_rules()
        else:
            rules = fallback_store.list_glossary()
        return jsonify([r.model_dump() if hasattr(r, "model_dump") else r for r in rules])

    @app.post("/api/v1/glossary")
    @rbac.require_role("Admin", "Reviewer")
    def upsert_glossary() -> Any:
        payload = request.get_json(silent=True) or {}
        if "id" not in payload or not payload["id"]:
            payload["id"] = str(uuid.uuid4())
        try:
            rule = GlossaryRule.model_validate(payload)
        except ValidationError as exc:
            return jsonify({"error": "Invalid GlossaryRule", "details": exc.errors()}), 400

        glossary_mgr = getattr(pipeline, "glossary", None)
        if glossary_mgr is not None and hasattr(glossary_mgr, "upsert_rule"):
            saved = glossary_mgr.upsert_rule(rule)
        elif glossary_mgr is not None and hasattr(glossary_mgr, "add_rule"):
            saved = glossary_mgr.add_rule(rule)
        else:
            saved = fallback_store.upsert_glossary(rule)

        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="GLOSSARY_UPSERT",
            resource_type="glossary_rule",
            resource_id=rule.id,
            details=f"{rule.rule_type}: {rule.source_term} -> {rule.target_lang}",
        )
        return jsonify(saved.model_dump() if hasattr(saved, "model_dump") else rule.model_dump()), 201

    @app.delete("/api/v1/glossary")
    @app.delete("/api/v1/glossary/<rule_id>")
    @rbac.require_role("Admin", "Reviewer")
    def delete_glossary(rule_id: str | None = None) -> Any:
        target_id = rule_id or request.args.get("id") or (request.get_json(silent=True) or {}).get("id")
        if not target_id:
            return jsonify({"error": "rule id is required"}), 400

        glossary_mgr = getattr(pipeline, "glossary", None)
        if glossary_mgr is not None and hasattr(glossary_mgr, "delete_rule"):
            deleted = bool(glossary_mgr.delete_rule(target_id))
        else:
            deleted = fallback_store.delete_glossary(target_id)

        if not deleted:
            return jsonify({"error": "Glossary rule not found"}), 404

        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="GLOSSARY_DELETE",
            resource_type="glossary_rule",
            resource_id=str(target_id),
        )
        return jsonify({"deleted": True, "id": target_id})

    # --- Translation Memory (TM) Endpoints ---

    @app.get("/api/v1/tm")
    def list_tm() -> Any:
        status = request.args.get("status")
        target_lang = request.args.get("target_lang")
        query = request.args.get("q")

        tm_mgr = getattr(pipeline, "tm_store", None) or getattr(pipeline, "tm", None)
        if tm_mgr is not None and hasattr(tm_mgr, "list_entries"):
            entries = tm_mgr.list_entries(status=status, target_lang=target_lang)
            if query:
                q_lower = query.lower()
                entries = [
                    e
                    for e in entries
                    if q_lower in e.source_text.lower()
                    or q_lower in e.translated_text.lower()
                ]
        else:
            entries = fallback_store.list_tm(status=status, target_lang=target_lang, query=query)
        return jsonify([e.model_dump() if hasattr(e, "model_dump") else e for e in entries])

    @app.post("/api/v1/tm/<entry_id>/status")
    @rbac.require_role("Admin", "Reviewer")
    def update_tm_status(entry_id: str) -> Any:
        payload = request.get_json(silent=True) or {}
        new_status = payload.get("status", "")
        valid_statuses = ("Auto-Translated", "Pending Review", "Approved", "Locked")
        if new_status not in valid_statuses:
            return jsonify({"error": f"Invalid status. Must be one of {list(valid_statuses)}"}), 400

        tm_mgr = getattr(pipeline, "tm_store", None) or getattr(pipeline, "tm", None)
        if tm_mgr is not None and hasattr(tm_mgr, "update_status"):
            updated = tm_mgr.update_status(entry_id, new_status)
        else:
            updated = fallback_store.update_tm_status(entry_id, new_status)

        if updated is None:
            return jsonify({"error": "TM entry not found"}), 404

        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="TM_STATUS_UPDATE",
            resource_type="tm_entry",
            resource_id=entry_id,
            details=f"status={new_status}",
        )
        return jsonify(updated.model_dump() if hasattr(updated, "model_dump") else updated)

    @app.get("/api/v1/tm/export")
    def export_tm() -> Any:
        fmt = request.args.get("format", "json").lower()
        tm_mgr = getattr(pipeline, "tm_store", None) or getattr(pipeline, "tm", None)
        if tm_mgr is not None and hasattr(tm_mgr, "list_entries"):
            entries = tm_mgr.list_entries()
        else:
            entries = fallback_store.list_tm()

        serialized = [e.model_dump() if hasattr(e, "model_dump") else e for e in entries]
        if fmt == "csv":
            buf = io.StringIO()
            fieldnames = [
                "id",
                "source_text",
                "normalized_text",
                "source_lang",
                "target_lang",
                "translated_text",
                "status",
                "app_context",
                "hit_count",
                "updated_at",
            ]
            writer = csv.DictWriter(buf, fieldnames=fieldnames)
            writer.writeheader()
            for row in serialized:
                writer.writerow(row)
            return Response(
                buf.getvalue(),
                mimetype="text/csv",
                headers={"Content-Disposition": "attachment; filename=tm_export.csv"},
            )
        return jsonify(serialized)

    @app.post("/api/v1/tm/import")
    @rbac.require_role("Admin", "Reviewer")
    def import_tm() -> Any:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict) and "entries" in payload:
            raw_entries = payload["entries"]
        elif isinstance(payload, list):
            raw_entries = payload
        else:
            return jsonify({"error": "Expected a JSON list of TM entries or {'entries': [...]}"}), 400

        parsed: list[TMEntry] = []
        try:
            for item in raw_entries:
                if isinstance(item, dict):
                    item.setdefault("id", str(uuid.uuid4()))
                    item.setdefault("normalized_text", str(item.get("source_text", "")).strip().lower())
                parsed.append(TMEntry.model_validate(item))
        except ValidationError as exc:
            return jsonify({"error": "Invalid TMEntry in import", "details": exc.errors()}), 400

        tm_mgr = getattr(pipeline, "tm_store", None) or getattr(pipeline, "tm", None)
        if tm_mgr is not None and hasattr(tm_mgr, "import_entries"):
            count = int(tm_mgr.import_entries(parsed))
        elif tm_mgr is not None and hasattr(tm_mgr, "store"):
            count = 0
            for item in parsed:
                tm_mgr.store(
                    source_text=item.source_text,
                    target_lang=item.target_lang,
                    translated_text=item.translated_text,
                    source_lang=item.source_lang,
                    status=item.status,
                    app_context=item.app_context,
                    entry_id=item.id or None,
                )
                count += 1
        else:
            count = fallback_store.import_tm(parsed)

        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="TM_IMPORT",
            resource_type="tm_entry",
            resource_id="batch",
            details=f"imported={count}",
        )
        return jsonify({"imported": count}), 201

    # --- Languages & Models Configuration ---

    @app.get("/api/v1/languages")
    def get_languages() -> Any:
        return jsonify(obs_store.list_languages())

    @app.post("/api/v1/languages")
    @rbac.require_role("Admin", "AppOwner")
    def upsert_language() -> Any:
        payload = request.get_json(silent=True) or {}
        lang_code = str(payload.get("lang_code", "")).strip()
        lang_name = str(payload.get("lang_name", "")).strip()
        if not lang_code or not lang_name:
            return jsonify({"error": "lang_code and lang_name are required"}), 400

        saved = obs_store.upsert_language(
            lang_code=lang_code,
            lang_name=lang_name,
            enabled=bool(payload.get("enabled", True)),
            is_rtl=bool(payload.get("is_rtl", False)),
        )
        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="LANGUAGE_UPSERT",
            resource_type="language",
            resource_id=lang_code,
            details=f"enabled={saved['enabled']}",
        )
        return jsonify(saved), 201

    @app.get("/api/v1/models")
    def get_models() -> Any:
        return jsonify(obs_store.list_models())

    @app.post("/api/v1/models")
    @rbac.require_role("Admin", "AppOwner")
    def upsert_model() -> Any:
        payload = request.get_json(silent=True) or {}
        model_id = str(payload.get("model_id", "")).strip()
        provider = str(payload.get("provider", "")).strip()
        model_name = str(payload.get("model_name", "")).strip()
        if not model_id or not provider or not model_name:
            return jsonify({"error": "model_id, provider, and model_name are required"}), 400

        saved = obs_store.upsert_model(
            model_id=model_id,
            provider=provider,
            model_name=model_name,
            enabled=bool(payload.get("enabled", True)),
            is_default=bool(payload.get("is_default", False)),
            config=payload.get("config") if isinstance(payload.get("config"), dict) else {},
        )
        actor, role = rbac.get_current_actor()
        audit_logger.record(
            actor=actor,
            role=role,
            action="MODEL_UPSERT",
            resource_type="model",
            resource_id=model_id,
            details=f"provider={provider}, default={saved['is_default']}",
        )
        return jsonify(saved), 201

    # --- Agents & Observability ---

    @app.get("/api/v1/agents")
    def list_agents() -> Any:
        return jsonify(obs_store.list_agents())

    @app.post("/api/v1/agents/heartbeat")
    def agent_heartbeat() -> Any:
        payload = request.get_json(silent=True) or {}
        agent_id = str(payload.get("agent_id", "")).strip()
        if not agent_id:
            return jsonify({"error": "agent_id is required"}), 400

        record = obs_store.record_heartbeat(
            agent_id=agent_id,
            app_name=str(payload.get("app_name", "")),
            process_name=str(payload.get("process_name", "")),
            platform=str(payload.get("platform", "windows")),
            status=str(payload.get("status", "online")),
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        )
        return jsonify(record)

    @app.get("/api/v1/metrics")
    def get_metrics() -> Any:
        limit = request.args.get("limit", 50, type=int)
        return jsonify(obs_store.get_metrics_summary(recent_limit=limit))

    @app.get("/api/v1/audit")
    def get_audit() -> Any:
        limit = request.args.get("limit", 100, type=int)
        actor = request.args.get("actor")
        action = request.args.get("action")
        resource_type = request.args.get("resource_type")
        events = audit_logger.list_events(
            limit=limit,
            actor=actor,
            action=action,
            resource_type=resource_type,
        )
        return jsonify([e.model_dump() for e in events])

    @app.get("/api/v1/logs")
    def get_logs() -> Any:
        limit = request.args.get("limit", 100, type=int)
        level = request.args.get("level")
        return jsonify(obs_store.list_logs(limit=limit, level=level))

    # --- Web Dashboard Reader Static Files ---

    @app.get("/demo-dashboard")
    def serve_demo_dashboard() -> Any:
        dashboard_path = os.path.join(reader_dir, "demo_dashboard.html")
        if os.path.isfile(dashboard_path):
            return send_from_directory(reader_dir, "demo_dashboard.html")
        return jsonify({"error": "Demo dashboard not found at web_reader/demo_dashboard.html"}), 404

    @app.get("/web-reader/<path:filename>")
    def serve_web_reader_static(filename: str) -> Any:
        target = os.path.join(reader_dir, filename)
        if os.path.isfile(target):
            return send_from_directory(reader_dir, filename)
        return jsonify({"error": "Web reader asset not found"}), 404

    # --- Admin Portal Static Files ---

    @app.get("/")
    def serve_portal_index() -> Any:
        index_path = os.path.join(portal_dir, "index.html")
        if os.path.isfile(index_path):
            return send_from_directory(portal_dir, "index.html")
        return jsonify(
            {
                "service": "module15-core-engine",
                "message": "Admin Portal static files not found at admin_portal/index.html",
            }
        ), 404

    @app.get("/<path:filename>")
    def serve_portal_static(filename: str) -> Any:
        if filename.startswith("api/"):
            return jsonify({"error": "Endpoint not found"}), 404
        target = os.path.join(portal_dir, filename)
        if os.path.isfile(target):
            return send_from_directory(portal_dir, filename)
        return jsonify({"error": "Static asset not found"}), 404

    return app
