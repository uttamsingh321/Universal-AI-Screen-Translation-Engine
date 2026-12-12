"""Static Web Reader asset Blueprint (no dashboard UI)."""

from __future__ import annotations

import os
from typing import Any

from flask import Blueprint, jsonify, send_from_directory


def create_portal_blueprint(reader_dir: str) -> Blueprint:
    bp = Blueprint("portal", __name__)

    @bp.get("/")
    def root_info() -> Any:
        return jsonify(
            {
                "service": "module15-core-engine",
                "status": "ok",
                "endpoints": [
                    "/health",
                    "/api/v1/translate/delta",
                    "/api/v1/translate/frame",
                    "/api/v1/translate/elements",
                ],
            }
        )

    @bp.get("/web-reader/<path:filename>")
    def serve_web_reader_static(filename: str) -> Any:
        target = os.path.join(reader_dir, filename)
        if os.path.isfile(target):
            return send_from_directory(reader_dir, filename)
        return jsonify({"error": "Web reader asset not found"}), 404

    return bp
