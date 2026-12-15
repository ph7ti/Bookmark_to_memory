"""Segurança da API local: token Bearer, anti-DNS rebinding (Host) e Origin estrito (§22)."""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

ALLOWED_HOSTS_RE = re.compile(
    r"^(127\.0\.0\.1|localhost|\[::1\]|testserver)(:\d+)?$",
    re.IGNORECASE,
)

ALLOWED_ORIGINS_RE = re.compile(
    r"^(chrome-extension://[a-z]{32}|moz-extension://[a-f0-9-]+|"
    r"http://(127\.0\.0\.1|localhost)(:\d+)?)$",
    re.IGNORECASE,
)


def load_or_create_local_token(data_dir: Path) -> str:
    """Lê ou gera o token secreto local do serviço (permissão 0600, nunca chave de IA)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    token_path = data_dir / ".local_api_token"
    if token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 24:
            return existing

    token = secrets.token_urlsafe(32)
    token_path.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass
    return token


def is_allowed_host(host_header: str | None) -> bool:
    if not host_header:
        return False
    return bool(ALLOWED_HOSTS_RE.match(host_header.strip()))


def is_allowed_origin(origin_header: str | None) -> bool:
    if not origin_header:
        return True
    return bool(ALLOWED_ORIGINS_RE.match(origin_header.strip()))


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    """Protege o serviço local contra DNS rebinding, origens externas e acesso sem Bearer."""

    def __init__(self, app: object, *, api_token: str) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.api_token = api_token

    async def dispatch(self, request: Request, call_next: object) -> Response:
        host = request.headers.get("host")
        if not is_allowed_host(host):
            return JSONResponse(
                status_code=403,
                content={"detail": "Host não permitido (proteção contra DNS rebinding)."},
            )

        origin = request.headers.get("origin")
        if not is_allowed_origin(origin):
            return JSONResponse(
                status_code=403,
                content={"detail": "Origin não permitido pelo serviço local."},
            )

        # Preflight CORS para extensão de navegador
        if request.method == "OPTIONS":
            headers = _cors_headers(origin)
            return Response(status_code=204, headers=headers)

        # `/health` é público apenas em loopback e não expõe dados
        if request.url.path != "/health":
            auth = request.headers.get("authorization", "")
            prefix = "Bearer "
            provided = auth[len(prefix) :].strip() if auth.startswith(prefix) else ""
            if not provided or not secrets.compare_digest(provided, self.api_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Token Bearer ausente ou inválido."},
                    headers=_cors_headers(origin),
                )

        response: Response = await call_next(request)  # type: ignore[operator]
        for key, value in _cors_headers(origin).items():
            response.headers[key] = value
        return response


def _cors_headers(origin: str | None) -> dict[str, str]:
    if not origin or not is_allowed_origin(origin):
        return {}
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type",
        "Vary": "Origin",
    }
