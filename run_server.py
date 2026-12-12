"""Launcher script for Module 15 Core Engine & Admin Portal server."""

from __future__ import annotations

import os

from core_engine.server import create_app


def main() -> None:
    host = os.environ.get("MODULE15_HOST", "127.0.0.1")
    port = int(os.environ.get("MODULE15_PORT", "8015"))
    db_path = os.environ.get("MODULE15_DB_PATH", "data/module15.db")

    app = create_app(db_path=db_path)
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
