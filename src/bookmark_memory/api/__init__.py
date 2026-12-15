"""Etapa 7 — API HTTP local segura (127.0.0.1/LAN + HMAC-SHA256 + Bearer + anti-DNS rebinding)."""

from bookmark_memory.api.app import create_app
from bookmark_memory.api.security import (
    LocalSecurityMiddleware,
    compute_request_signature,
    is_allowed_host,
    is_allowed_origin,
    load_or_create_local_token,
    load_or_create_signing_key,
    verify_hmac_signature,
)

__all__ = [
    "LocalSecurityMiddleware",
    "compute_request_signature",
    "create_app",
    "is_allowed_host",
    "is_allowed_origin",
    "load_or_create_local_token",
    "load_or_create_signing_key",
    "verify_hmac_signature",
]
