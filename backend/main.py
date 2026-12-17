"""ASGI entrypoint for Vercel FastAPI deployment (preserves `app` package context)."""

from app.main import app

__all__ = ["app"]
