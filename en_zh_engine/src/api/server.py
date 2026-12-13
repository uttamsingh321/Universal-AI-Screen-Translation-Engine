"""Production REST API server for Universal Translation Engine (en <-> zh-CN).

Exposes:
- POST /translate and POST /api/translate
- GET  /universal-translator.js (browser embed script)
- GET  /health
- GET  /stats
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

from src.engine.translator import CentralTranslator

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = PROJECT_ROOT / "web"


def create_app(translator: CentralTranslator | None = None) -> Flask:
    app = Flask(__name__)

    allowed_origins_env = os.environ.get("ALLOWED_ORIGINS", "*").strip()
    origins: Any = "*" if allowed_origins_env == "*" else [o.strip() for o in allowed_origins_env.split(",") if o.strip()]
    CORS(app, resources={r"/*": {"origins": origins}})

    engine = translator or CentralTranslator()
    app.extensions["translator"] = engine

    @app.after_request
    def _add_pna_headers(response: Any) -> Any:
        response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response

    @app.get("/health")
    def health() -> Any:
        return jsonify(
            {
                "status": "ok",
                "service": "universal-translation-engine-en-zh",
                "seed_dict_entries": len(engine._seed_dict),
                "model_meta": engine.model.meta if engine.model is not None else {"model_type": "seed_compositional"},
            }
        )

    @app.get("/stats")
    def stats() -> Any:
        return jsonify(
            {
                "stats": engine.stats,
                "tm_l1_size": len(engine._tm_l1),
                "seed_dict_entries": len(engine._seed_dict),
                "model_meta": engine.model.meta if engine.model is not None else {"model_type": "seed_compositional"},
            }
        )

    @app.get("/universal-translator.js")
    @app.get("/api/universal-translator.js")
    def serve_web_script() -> Any:
        return send_from_directory(str(WEB_DIR), "universal-translator.js", mimetype="application/javascript")

    @app.post("/translate")
    @app.post("/api/translate")
    def translate() -> Any:
        expected_key = os.environ.get("TRANSLATE_API_KEY", "ute_live_xhr_9f8a7c6b5d4e3f2a1b0c9d8e7f6a5b4c")
        if expected_key:
            provided = request.headers.get("X-API-Key") or (
                request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            )
            if provided != expected_key:
                return jsonify({"error": "Invalid or missing X-API-Key"}), 401

        payload = request.get_json(silent=True) or {}
        elements = payload.get("elements")
        if not isinstance(elements, list):
            return jsonify({"error": "'elements' list is required"}), 400

        app_id = str(payload.get("appId", "xhr-ismartux-web"))
        locale_source = str(payload.get("localeSource", "en"))
        locale_target = str(payload.get("localeTarget", "zh-CN"))

        result = engine.translate_elements(
            app_id=app_id,
            locale_source=locale_source,
            locale_target=locale_target,
            elements=elements,
        )
        return jsonify(result)

    return app


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    application = create_app()
    try:
        from gevent.pywsgi import WSGIServer  # type: ignore

        print(f"[API] Starting production Gevent WSGI server on http://{host}:{port}")
        WSGIServer((host, port), application).serve_forever()
    except ImportError:
        application.run(host=host, port=port, debug=False)
