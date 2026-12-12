"""Production WSGI entrypoint for Gunicorn / Gevent / Waitress."""

from src.api.server import create_app

app = create_app()
