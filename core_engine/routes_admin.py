"""Admin, Governance, Glossary, TM, and Observability Blueprint."""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

from flask import Blueprint, Response, jsonify, request
from pydantic import ValidationError

from core_engine.adapters import AdapterRegistry
from core_engine.audit import AuditLogger, ObservabilityStore
from core_engine.auth import RBACManager, VALID_ROLES
from shared_contracts import GlossaryRule, TMEntry


def create_admin_blueprint(
    db_path: str,
    rbac: RBACManager,
    audit_logger: AuditLogger,
    obs_store: ObservabilityStore,
    registry: AdapterRegistry,
    pipeline: Any,
    fallback_store: Any,
) -> Blueprint:
    bp = Blueprint("admin", __name__)

    @bp.get("/health")
    def health() -> Any:
        return jsonify(
            {
                "status": "ok",
                "service": "module15-core-engine",
                "adapters": registry.list_adapters(),
                "db_path": db_path,
            }
        )

    @bp.post("/api/v1/auth/login")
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
            details=f"Issued JWT for role {role}",
        )
        return jsonify(
            {
                "token": token,
                "access_token": token,
                "token_type": "Bearer",
                "username": username,
                "role": role,
                "expires_in": rbac.token_ttl_seconds,
            }
        )

    @bp.get("/api/v1/glossary")
    def get_glossary() -> Any:
        glossary_mgr = getattr(pipeline, "glossary", None)
        if glossary_mgr is not None and hasattr(glossary_mgr, "list_rules"):
            rules = glossary_mgr.list_rules()
        else:
            rules = fallback_store.list_glossary()
        return jsonify([r.model_dump() if hasattr(r, "model_dump") else r for r in rules])

    @bp.post("/api/v1/glossary")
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

    @bp.delete("/api/v1/glossary")
    @bp.delete("/api/v1/glossary/<rule_id>")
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

    @bp.get("/api/v1/tm")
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
                    if q_lower in e.source_text.lower() or q_lower in e.translated_text.lower()
                ]
        else:
            entries = fallback_store.list_tm(status=status, target_lang=target_lang, query=query)
        return jsonify([e.model_dump() if hasattr(e, "model_dump") else e for e in entries])

    @bp.post("/api/v1/tm/<entry_id>/status")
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

    @bp.get("/api/v1/tm/export")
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

    @bp.post("/api/v1/tm/import")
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

    @bp.get("/api/v1/languages")
    def get_languages() -> Any:
        return jsonify(obs_store.list_languages())

    @bp.post("/api/v1/languages")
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

    @bp.get("/api/v1/models")
    def get_models() -> Any:
        return jsonify(obs_store.list_models())

    @bp.post("/api/v1/models")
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

    @bp.get("/api/v1/agents")
    def list_agents() -> Any:
        return jsonify(obs_store.list_agents())

    @bp.post("/api/v1/agents/heartbeat")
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

    @bp.get("/api/v1/metrics")
    def get_metrics() -> Any:
        limit = request.args.get("limit", 50, type=int)
        return jsonify(obs_store.get_metrics_summary(recent_limit=limit))

    @bp.get("/api/v1/audit")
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

    @bp.get("/api/v1/logs")
    def get_logs() -> Any:
        limit = request.args.get("limit", 100, type=int)
        level = request.args.get("level")
        return jsonify(obs_store.list_logs(limit=limit, level=level))

    return bp
