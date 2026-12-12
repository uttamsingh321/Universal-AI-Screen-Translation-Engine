"""Flask REST API & integration server factory for Module 15 Core Engine."""

from __future__ import annotations

import os
from typing import Any

from flask import Flask
from flask_cors import CORS

from core_engine.adapters import AdapterRegistry, create_default_registry
from core_engine.audit import AuditLogger, ObservabilityStore
from core_engine.auth import RBACManager
from core_engine.routes_admin import create_admin_blueprint
from core_engine.routes_portal import create_portal_blueprint
from core_engine.routes_translate import create_translate_blueprint
from core_engine.runtime_helpers import (
    DEFAULT_WEB_READER_DIR,
    load_overlay_renderer,
    load_translation_pipeline,
)

DEFAULT_CORS_ORIGINS = "http://127.0.0.1:8015,http://localhost:8015"


def _parse_cors_origins() -> Any:
    raw = os.environ.get("MODULE15_CORS_ORIGINS", DEFAULT_CORS_ORIGINS).strip()
    if raw == "*":
        return "*"
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    return origins or ["http://127.0.0.1:8015", "http://localhost:8015"]


def create_app(
    db_path: str = "data/module15.db",
    jwt_secret: str | None = None,
    adapter_registry: AdapterRegistry | None = None,
    web_reader_dir: str | None = None,
    **_unused: Any,
) -> Flask:
    """Create and configure the Module 15 Flask application."""
    app = Flask(__name__)
    CORS(app, resources={r"/*": {"origins": _parse_cors_origins()}})

    reader_dir = web_reader_dir or DEFAULT_WEB_READER_DIR
    rbac = RBACManager(secret=jwt_secret)
    audit_logger = AuditLogger(db_path=db_path)
    obs_store = ObservabilityStore(db_path=db_path)
    registry = adapter_registry or create_default_registry()
    pipeline, fallback_store = load_translation_pipeline(db_path=db_path)
    overlay_renderer = load_overlay_renderer()

    app.extensions["rbac"] = rbac
    app.extensions["audit_logger"] = audit_logger
    app.extensions["obs_store"] = obs_store
    app.extensions["adapter_registry"] = registry
    app.extensions["pipeline"] = pipeline

    app.register_blueprint(
        create_translate_blueprint(obs_store, registry, pipeline, overlay_renderer)
    )
    app.register_blueprint(
        create_admin_blueprint(
            db_path, rbac, audit_logger, obs_store, registry, pipeline, fallback_store
        )
    )
    app.register_blueprint(create_portal_blueprint(reader_dir))

    return app
