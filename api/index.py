"""Vercel Serverless Function entrypoint for Module 15 Translation Engine."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Vercel filesystem is read-only outside /tmp
os.environ.setdefault("MODULE15_ENV", "dev")
os.environ.setdefault("MODULE15_CORS_ORIGINS", "*")

from core_engine.server import create_app  # noqa: E402

app = create_app(db_path="/tmp/module15.db")
