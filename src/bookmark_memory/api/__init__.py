"""Etapa 7 — API HTTP local segura (127.0.0.1 + Bearer + anti-DNS rebinding)."""

from bookmark_memory.api.app import create_app
from bookmark_memory.api.security import (
    LocalSecurityMiddleware,
    is_allowed_host,
    is_allowed_origin,
    load_or_create_local_token,
)

__all__ = [
    "LocalSecurityMiddleware",
    "create_app",
    "is_allowed_host",
    "is_allowed_origin",
    "load_or_create_local_token",
]
