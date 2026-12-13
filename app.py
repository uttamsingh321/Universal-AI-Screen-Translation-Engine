"""Root Flask entrypoint for Vercel zero-config Flask deployment."""

from api.index import app

__all__ = ["app"]
